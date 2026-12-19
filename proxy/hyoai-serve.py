#!/usr/bin/env python3
"""Serve the static HYOAI chat UI and pair it with a gewell server on one origin.

HYOAI is a browser-only app, so the chat requests go straight from the page to
the inference API. gewell sends no CORS headers at all, which would make a
cross-origin call fail; this server therefore puts both behind one origin:

    http://host:8888/            -> the static build in --site
    http://host:8888/llm/v1/...  -> http://127.0.0.1:8889/v1/...  (gewell)

so the UI can use the relative baseUrl "/llm" from config.json. Streamed
answers (SSE) are forwarded chunk by chunk with a flush per read.

/config.json is served from --config when that file exists, which lets the
model list be edited without rebuilding the site.

Network access control: with --keys-file every /llm call needs an OpenAI-style
bearer key (or x-api-key). Keys are minted by buddy-keys.py and mean nothing to
gewell, which keeps running unauthenticated on loopback.

The site itself stays public on purpose: anyone can load the page, but nobody
can ask the model anything without a key. This program never hands a key out,
not even inside config.json, because a credential that reaches every visitor
protects nothing. Each owner enters theirs once in the UI (Settings -> Models
-> API key); HYOAI keeps it in that browser's localStorage and sends it as
Authorization: Bearer.

The global system prompt (config.json key "systemPrompt") is handed to the
browser the same way rather than bolted onto every request: the served HTML
seeds it into lc:settings, where HYOAI shows and edits it under Settings ->
Behaviour. A prompt nobody can read in the interface is a prompt nobody can
correct, so server-side injection is left to --system-prompt.

Voice input: with --mic the served HTML carries a small injected script that
records the microphone and posts it to an OpenAI-compatible ASR service
(--asr-url, default the parakeet endpoint on the web host) through /asr, which
uses the same api-key gate as /llm. The same flag lets this proxy transcribe
input_audio attachments inline: every audio part is replaced by its transcript
before the request reaches gewell, which cannot hear.
"""

import argparse
import base64
import binascii
import hashlib
import hmac
import http.client
import ipaddress
import json
import mimetypes
import os
import re
import signal
import socket
import ssl
import sys
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin, urlsplit

import fluxctl  # local module next to this script

HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
              "te", "trailers", "transfer-encoding", "upgrade"}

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

TEXT_TYPES = {"application/json", "application/javascript", "application/manifest+json",
              "image/svg+xml", "text/html", "text/css", "text/plain", "text/javascript"}


# ---------- api keys: a network gate, independent of the model server ----------

def load_keys(path, _cache={}):
    """Read the key store named by --keys-file, cached by mtime.

    Returns (keys, default_label). An entry holds either a plaintext "value"
    (the file lives outside the repository, mode 0600) or a "sha256" digest for
    those who prefer hashes. The default label only tells buddy-keys.py which
    key is primary; nothing here passes a key to a client. A missing or
    unreadable file yields no keys, which leaves the gate off.
    """
    if not path:
        return [], None
    try:
        stamp = os.stat(path).st_mtime
    except OSError:
        return [], None
    hit = _cache.get(path)
    if hit and hit[0] == stamp:
        return hit[1], hit[2]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            store = json.load(handle)
    except (OSError, ValueError) as exc:
        sys.stderr.write("keys file %s unreadable: %s\n" % (path, exc))
        return [], None
    keys = [entry for entry in store.get("keys", [])
            if isinstance(entry, dict) and (entry.get("value") or entry.get("sha256"))]
    default = store.get("default")
    _cache[path] = (stamp, keys, default)
    return keys, default


def provided_key(headers):
    """Read the credential from Authorization: Bearer ... or x-api-key."""
    value = (headers.get("authorization") or headers.get("x-api-key") or "").strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    return value


def match_key(candidate, keys):
    """Label of the matching key, or None. Compare per entry in constant time."""
    if not candidate:
        return None
    digest = hashlib.sha256(candidate.encode()).hexdigest()
    for entry in keys:
        value = entry.get("value")
        if value and hmac.compare_digest(value, candidate):
            return entry.get("label") or "key"
        hashed = entry.get("sha256")
        if hashed and hmac.compare_digest(hashed.lower(), digest):
            return entry.get("label") or "key"
    return None




def normalize_max_tokens(body, default):
    """Fill in the output cap a request leaves out.

    HYOAI only sends max_tokens when the user filled the field, and its
    "unlimited" entry is -1, which gewell rejects (1..context). gewell itself
    defaults to 256 tokens, which cuts answers off silently. Returns
    (body, cap) where cap is 0 when nothing was changed.
    """
    if not body:
        return body, 0
    try:
        payload = json.loads(body)
    except ValueError:
        return body, 0
    if not isinstance(payload, dict):
        return body, 0
    current = payload.get("max_tokens")
    if isinstance(current, int) and current > 0:
        return body, 0
    payload["max_tokens"] = default
    return json.dumps(payload).encode(), default


def budget_error(resp_body):
    """True when gewell refused because prompt plus output exceed the KV budget."""
    return b"exceed the configured GPU KV capacity" in resp_body or b"budget" in resp_body


# ---------- voice input: ASR forwarding and audio attachment transcription ----------

ASR_MAX_BODY_BYTES = 64 * 1024 * 1024     # upload cap for forwarded /asr requests
ASR_CONNECT_TIMEOUT = 5.0                 # seconds to establish the ASR connection
ASR_READ_TIMEOUT = 120.0                  # seconds to wait for one transcription
ASR_MAX_AUDIO_BYTES = 20 * 1024 * 1024   # decoded size of a single attachment


class AsrError(Exception):
    """An ASR failure that should reach the client as an HTTP error."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def parse_asr_url(url):
    """Split --asr-url into (scheme, host, port, base_path)."""
    parts = urlsplit(url if "://" in url else "https://" + url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname, port, parts.path.rstrip("/")


def asr_exchange(mic, method, rest, headers, body):
    """Send one request to the ASR service, return (status, content_type, payload).

    The service answers in one piece, so the response is read fully here. The
    caller's credentials are never forwarded: /asr was gated here already, and
    the service only ever sees this proxy's connection.
    """
    scheme, host, port, base = mic["target"]
    raw = socket.create_connection((host, port), timeout=ASR_CONNECT_TIMEOUT)
    if scheme == "https":
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
    else:
        sock = raw
    sock.settimeout(ASR_READ_TIMEOUT)
    factory = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = factory(host, port)
    conn.sock = sock
    try:
        conn.putrequest(method, base + rest, skip_host=False)
        conn.putheader("connection", "close")
        for name, value in headers.items():
            if name.lower() in HOP_BY_HOP:
                continue
            if name.lower() in ("host", "authorization", "x-api-key", "cookie"):
                continue
            conn.putheader(name, value)
        conn.endheaders(body)
        resp = conn.getresponse()
        payload = resp.read()
        return resp.status, resp.getheader("content-type") or "application/json", payload
    finally:
        conn.close()


def build_multipart(boundary, filename, data):
    """Multipart body with the two fields the transcription endpoint expects.

    The model field stays out: the service falls back to its configured default
    model, so switching languages means restarting the service, not editing
    clients.
    """
    head = b"--" + boundary + b"\r\n"
    out = [head,
           b'Content-Disposition: form-data; name="response_format"\r\n\r\njson\r\n',
           head,
           ('Content-Disposition: form-data; name="file"; filename="%s"\r\n' % filename).encode(),
           b"Content-Type: application/octet-stream\r\n\r\n",
           data + b"\r\n",
           b"--" + boundary + b"--\r\n"]
    return b"".join(out)


def transcribe_bytes(mic, data, ext):
    """One ASR call returning the transcript text, or an AsrError."""
    if len(data) > ASR_MAX_AUDIO_BYTES:
        raise AsrError(413, "audio too large: %d MB exceeds the %d MB limit"
                       % (len(data) // (1024 * 1024), ASR_MAX_AUDIO_BYTES // (1024 * 1024)))
    boundary = uuid.uuid4().hex.encode()
    body = build_multipart(boundary, "audio." + ext, data)
    headers = {"content-type": "multipart/form-data; boundary=" + boundary.decode(),
               "content-length": str(len(body)), "accept": "application/json"}
    status, _ctype, payload = asr_exchange(mic, "POST", "/v1/audio/transcriptions",
                                           headers, body)
    if status != 200:
        raise AsrError(502, "asr service answered %d: %s"
                       % (status, payload[:160].decode("utf-8", "replace")))
    try:
        text = json.loads(payload.decode("utf-8", "replace")).get("text", "")
    except ValueError:
        raise AsrError(502, "asr service answered with invalid json")
    text = text.strip()
    if not text:
        raise AsrError(502, "asr service returned an empty transcript")
    return text


def transcribe_input_audio(mic, body):
    """Replace every input_audio part in a chat body with its transcript.

    Returns (new_body, count). The first failure raises AsrError so the client
    sees a clear error instead of a silently dropped attachment.
    """
    payload = json.loads(body)
    count = 0
    for message in payload.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for index, part in enumerate(content):
            if not isinstance(part, dict) or part.get("type") != "input_audio":
                continue
            audio = part.get("input_audio") or {}
            try:
                raw = base64.b64decode(audio.get("data") or "")
            except (ValueError, TypeError):
                raise AsrError(400, "input_audio part is not valid base64")
            ext = (audio.get("format") or "wav").strip().lower() or "wav"
            text = transcribe_bytes(mic, raw, ext)
            content[index] = {"type": "text", "text": "(Audio transcript) " + text}
            count += 1
    if not count:
        return body, 0
    return json.dumps(payload, ensure_ascii=False).encode("utf-8"), count


class Upstream:
    def __init__(self, host, port, prefix):
        self.host = host
        self.port = port
        self.prefix = prefix

    def exchange(self, method, rest, headers, body):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=None)
        conn.putrequest(method, rest, skip_host=False)
        for name, value in headers.items():
            if name.lower() in HOP_BY_HOP or name.lower() == "host":
                continue
            conn.putheader(name, value)
        conn.putheader("connection", "close")
        conn.endheaders(body)
        return conn, conn.getresponse()



# gemma4-31b-g32 with fp8 KV, verified against the gewell startup event:
#   kv 2048 MiB -> 64,512 tokens, kv 4096 MiB -> 146,432 tokens per request.
# The per-request sliding-window ring is reserved out of the same pool, so the
# usable horizon is (pool_bytes - ring_bytes) / bytes_per_global_token, floored
# to whole global pages of 256 tokens.
LOCAL_RING_BYTES = 50 * 16 * 1024 * 2 * 272   # 425 MiB per execution (fp8)
GLOBAL_BYTES_PER_TOKEN = 26_240               # 10 full layers, 4 heads, fp8 rows
GLOBAL_PAGE_TOKENS = 256
CAPACITY_METRIC = "gewell:kv_cache_capacity_bytes"


def fetch_capacity(upstream, timeout=3.0):
    """Read the GPU KV pool size from gewell's own /metrics output."""

    conn, resp = upstream.exchange("GET", "/metrics", {"accept": "text/plain"}, None)
    try:
        body = resp.read().decode("utf-8", "replace")
    finally:
        conn.close()
    pattern = re.compile(r'^%s\{[^}]*tier="gpu"[^}]*\}\s+([0-9.]+)' % re.escape(CAPACITY_METRIC),
                         re.MULTILINE)
    match = pattern.search(body)
    return int(float(match.group(1))) if match else None


def derive_context_tokens(upstream):
    """Context horizon of one request, taken from the live KV pool size."""
    try:
        capacity = fetch_capacity(upstream)
    except (OSError, ValueError):
        return None
    if not capacity:
        return None
    usable = capacity - LOCAL_RING_BYTES
    if usable <= 0:
        return 0
    return (usable // GLOBAL_BYTES_PER_TOKEN) // GLOBAL_PAGE_TOKENS * GLOBAL_PAGE_TOKENS


class Props:
    """llama.cpp-style GET /props answers, so HYOAI reads real capabilities
    (context size, attachment modalities, tool support) from the server that is
    actually running instead of trusting a static config entry."""

    def __init__(self, upstream, options):
        self.upstream = upstream
        self.options = options
        self.cached = None
        self.fetched_at = 0.0

    def model_alias(self):
        conn, resp = self.upstream.exchange("GET", "/v1/models", {"accept": "application/json"}, None)
        try:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        finally:
            conn.close()
        rows = data.get("data") or []
        return rows[0]["id"] if rows and isinstance(rows[0], dict) else self.options.model

    def snapshot(self):
        if self.cached and time.time() - self.fetched_at < self.options.props_ttl:
            return self.cached
        n_ctx = self.options.ctx or derive_context_tokens(self.upstream) or self.options.ctx_fallback
        try:
            alias = self.model_alias()
        except (OSError, ValueError):
            alias = self.options.model
        body = {
            "model_path": self.options.model_path,
            "model_alias": alias,
            "total_slots": self.options.slots,
            "build_info": self.options.build_info,
            "default_generation_settings": {"n_ctx": int(n_ctx)},
            "chat_template_caps": {"supports_tool_calls": bool(self.options.tools)},
            "modalities": {"vision": bool(self.options.vision), "audio": bool(self.options.audio)},
        }
        self.cached = body
        self.fetched_at = time.time()
        return body


SKIN_IDS = ("flat", "soft", "contrast", "warm", "forest", "dim")
LANG_IDS = ("en", "fr", "de")
THEME_IDS = ("system", "light", "dark")
CHAT_WIDTH_IDS = ("medium", "large", "xlarge")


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


def inject_system_prompt(body, prompt, only_if_absent=False):
    """Prepend prompt as a system message to a chat request body.

    Returns (body_bytes, action) with action one of "injected", "kept", "none".
    The prompt is placed first and kept byte-identical so it stays inside
    gewell's prefix-cache hit region; a conversation's own system prompt is kept
    right after it. A history that already carries the prompt is left alone.
    """
    if not body or not prompt:
        return body, "none"
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return body, "none"
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return body, "none"
    first = messages[0] if messages else None
    if isinstance(first, dict) and first.get("role") == "system":
        if first.get("content") == prompt:
            return body, "kept"
        if only_if_absent:
            return body, "kept"
    payload["messages"] = [{"role": "system", "content": prompt}] + messages
    return json.dumps(payload).encode(), "injected"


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
        "if(d.lang&&L.indexOf(d.lang)>=0&&(EF||raw('lc:locale')==null)){"
        "put('lc:locale',d.lang);if(el)el.lang=d.lang;}"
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

# ---------- image generation (stub tool over MCP) ----------

# MCP streamable-HTTP subset the browser client needs: initialize handshake,
# tool listing and tool calls. Written by hand so the proxy stays dependency-free.
MCP_SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
MCP_DEFAULT_PROTOCOL = "2025-03-26"
MCP_SERVER_INFO = {"name": "aibuddy-images", "version": "0.1.0"}
MCP_BODY_LIMIT = 1_000_000
MCP_RATE_WINDOW_S = 3600.0


class McpRateLimiter:
    """Fixed-window counter of tools/call messages per client IP."""

    def __init__(self, limit, exempt=None):
        self.limit = int(limit or 0)
        self.exempt = set(exempt or ())
        self.lock = threading.Lock()
        self.hits = {}

    def allow(self, ip):
        if not self.limit or ip in self.exempt:
            return True
        now = time.time()
        with self.lock:
            if len(self.hits) > 512:
                self.hits = {k: v for k, v in self.hits.items()
                             if now - v[0] < MCP_RATE_WINDOW_S}
            entry = self.hits.get(ip)
            if entry is None or now - entry[0] >= MCP_RATE_WINDOW_S:
                self.hits[ip] = [now, 1]
                return True
            entry[1] += 1
            return entry[1] <= self.limit

IMAGE_TOOL = {
    "name": "generate_image",
    "description": "Generate an image from a text prompt; accepts an optional input "
                   "image for edits. Returns a link to the generated image.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "prompt": {"type": "string",
                       "description": "What the image should show"},
            "image": {"type": "object",
                      "description": "Optional input image, shaped like a chat "
                                     "content part for edits",
                      "properties": {
                          "data": {"type": "string",
                                   "description": "base64 payload or data URL"},
                          "url": {"type": "string",
                                  "description": "image URL; /img/... links from "
                                  "earlier tool results resolve on this site and "
                                  "data URIs are accepted; never invent external "
                                  "URLs"},
                      },
                      "additionalProperties": False},
            "width": {"type": "integer",
                      "description": "Output width in pixels, multiple of 32 "
                                     "(default 1024)"},
            "height": {"type": "integer",
                       "description": "Output height in pixels, multiple of 32 "
                                      "(default 1024)"},
        },
        "required": ["prompt"],
        "additionalProperties": False,
    },
}


class ImageJobs:
    """Job records of the generate_image tool.

    Stub jobs complete at once; flux jobs stay pending until the orchestrator
    thread finishes them. The record shape (status, phase, url, created) is the
    same for both, so callers never need to know the backend.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}
        self._seq = 0

    def create(self, prompt, image, backend="stub", width=None, height=None):
        with self._lock:
            self._seq += 1
            job_id = "%s-%04d" % (uuid.uuid4().hex[:8], self._seq)
            done = backend == "stub"
            job = {"id": job_id, "prompt": prompt, "image": image,
                   "created": time.time(), "backend": backend,
                   "width": width, "height": height,
                   "status": "done" if done else "pending",
                   "phase": "done" if done else "queued",
                   "url": "/img/%s.png" % job_id}
            self._jobs[job_id] = job
            return job

    def get(self, job_id):
        with self._lock:
            return self._jobs.get(job_id)


def _mcp_ok(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _mcp_error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def _rpc_items(message):
    """Return every JSON-RPC item of a message or batch."""
    return message if isinstance(message, list) else [message]


def _has_tool_call(message):
    """True when the message (or any batch entry) calls tools/call."""
    return any(isinstance(item, dict) and item.get("method") == "tools/call"
               for item in _rpc_items(message))


def _first_rpc_id(message):
    for item in _rpc_items(message):
        if isinstance(item, dict) and "id" in item:
            return item["id"]
    return None


def _client_ip(handler):
    """Best-effort client IP: forwarded headers first, peer address last."""
    forwarded = handler.headers.get("x-forwarded-for") or ""
    first = forwarded.split(",")[0].strip()
    if first:
        return first
    real = (handler.headers.get("x-real-ip") or "").strip()
    return real or handler.client_address[0]


IMAGE_MAX_INPUT_BYTES = 20 * 1024 * 1024


def _fetch_public_image(url, base=None):
    """Fetch an image URL, refusing loopback and private network targets.

    @param url - http(s) image URL from a tool argument; scheme-less links are
                 resolved against base so /img/... echoes work
    @param base - optional site base URL such as https://site.example/
    @returns (bytes, content type)
    @raises ValueError on unusable URLs or oversized payloads
    """
    parts = urlsplit(url)
    if not parts.scheme and base:
        url = urljoin(base, url)
        parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError("image url must be http or https")
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port)
    except socket.gaierror:
        raise ValueError("image url host does not resolve")
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        if (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_unspecified):
            raise ValueError("image url points to a private network address")
    req = urllib.request.Request(url, headers={"User-Agent": "aibuddy-proxy"})
    try:
        resp = urllib.request.urlopen(req, timeout=30)
        raw = resp.read(IMAGE_MAX_INPUT_BYTES + 1)
        ctype = (resp.headers.get("Content-Type") or "image/png").split(";")[0].strip()
    except OSError as exc:
        raise ValueError("image url fetch failed: %s (url: %s)"
                         % (exc, url[:300]))
    if len(raw) > IMAGE_MAX_INPUT_BYTES:
        raise ValueError("image url payload exceeds %s bytes" % IMAGE_MAX_INPUT_BYTES)
    return raw, ctype or "image/png"


def _image_input_bytes(image_arg, base=None):
    """Decode the optional tool image argument into upload bytes.

    @param image_arg - None, {"data": base64 or data URL} or {"url": ...}
    @param base - optional site base for resolving scheme-less /img/ links
    @returns (bytes or None, filename, content type)
    @raises ValueError on unusable or oversized input
    """
    if not image_arg:
        return None, None, None
    if not isinstance(image_arg, dict):
        raise ValueError("image argument must be an object")
    data = image_arg.get("data")
    url = image_arg.get("url")
    if isinstance(url, str) and url.startswith("data:"):
        # Models echo attachment data URIs into the url field; a data URI is
        # not a network target, so decode it like a data payload instead.
        data = url
    if isinstance(data, str) and data:
        ctype = "image/png"
        payload = data
        if data.startswith("data:"):
            header, _, payload = data.partition(",")
            mime = header[5:].partition(";")[0].strip()
            if mime:
                ctype = mime
        try:
            raw = base64.b64decode(payload, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("image data is not valid base64")
        if len(raw) > IMAGE_MAX_INPUT_BYTES:
            raise ValueError("image data exceeds %s bytes" % IMAGE_MAX_INPUT_BYTES)
        ext = {"image/jpeg": "jpg", "image/webp": "webp"}.get(ctype, "png")
        return raw, "input.%s" % ext, ctype
    if isinstance(url, str) and url:
        raw, ctype = _fetch_public_image(url, base)
        ext = {"image/jpeg": "jpg", "image/webp": "webp"}.get(ctype, "png")
        return raw, "input.%s" % ext, ctype
    raise ValueError("image argument has neither data nor url")


def _start_flux_job(msg_id, flux, jobs, prompt, args, base=None):
    """Create a flux job and hand it to the orchestrator thread.

    @returns the JSON-RPC result object for the tool call
    """
    image_arg = args.get("image")
    kind = "none"
    if isinstance(image_arg, dict):
        if image_arg.get("data"):
            kind = "data payload (%d chars)" % len(str(image_arg.get("data")))
        elif image_arg.get("url"):
            kind = "url %s" % str(image_arg.get("url"))[:200]
    print("generate_image call: prompt %r, image arg: %s"
          % (prompt[:80], kind), flush=True)
    try:
        image_bytes, image_name, image_type = _image_input_bytes(image_arg, base)
    except ValueError as exc:
        return _mcp_error(msg_id, -32602, str(exc))
    job = jobs.create(prompt, args.get("image"), backend="flux",
                      width=args.get("width"), height=args.get("height"))
    orchestrator = flux["orchestrator"]
    thread = threading.Thread(
        target=orchestrator.run,
        args=(job, prompt, args.get("width"), args.get("height"),
              image_bytes, image_name, image_type),
        daemon=True)
    thread.start()
    text = ("Image generation started (job %s). The image appears at %s once the "
            "job reports done; progress is readable at /img/%s.json.\n"
            "Include this markdown image link in your final reply so the reader "
            "sees the picture: ![generated image](%s)\nPrompt: %s"
            % (job["id"], job["url"], job["id"], job["url"], prompt[:500]))
    return _mcp_ok(msg_id, {"content": [{"type": "text", "text": text}],
                            "isError": False})


def mcp_handle_message(message, jobs, sessions, session_id=None, flux=None,
                       base=None):
    """Handle one JSON-RPC message of the MCP subset.

    @param message - Parsed request, notification or batch entry
    @param jobs - ImageJobs store the tool call records into
    @param sessions - Set of issued session ids
    @param session_id - Session id from the request header, or None
    @param flux - None for the stub backend, else the flux orchestration dict
    @returns (http status, extra headers, payload or None for a notification)
    """
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return 400, {}, _mcp_error(None, -32600, "invalid request")
    method = message.get("method")
    msg_id = message.get("id")
    if not isinstance(method, str):
        return 400, {}, _mcp_error(msg_id, -32600, "invalid request")
    if msg_id is None:
        # Notifications (initialized, cancelled, ...) are fire-and-forget.
        return 202, {}, None
    if method == "initialize":
        params = message.get("params") or {}
        requested = params.get("protocolVersion")
        version = requested if requested in MCP_SUPPORTED_PROTOCOLS else MCP_DEFAULT_PROTOCOL
        session_id = uuid.uuid4().hex
        sessions.add(session_id)
        result = {"protocolVersion": version,
                  "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": MCP_SERVER_INFO}
        return 200, {"mcp-session-id": session_id}, _mcp_ok(msg_id, result)
    if method.startswith("notifications/"):
        return 202, {}, None
    if session_id is None or session_id not in sessions:
        return 404, {}, _mcp_error(msg_id, -32001, "session not found")
    if method == "ping":
        return 200, {}, _mcp_ok(msg_id, {})
    if method == "tools/list":
        return 200, {}, _mcp_ok(msg_id, {"tools": [IMAGE_TOOL]})
    if method == "tools/call":
        params = message.get("params") or {}
        if params.get("name") != IMAGE_TOOL["name"]:
            return 200, {}, _mcp_error(msg_id, -32602, "unknown tool")
        args = params.get("arguments") or {}
        prompt = args.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return 200, {}, _mcp_error(msg_id, -32602, "prompt is required")
        if flux and flux.get("orchestrator") is not None:
            return 200, {}, _start_flux_job(msg_id, flux, jobs, prompt.strip(),
                                            args, base)
        job = jobs.create(prompt.strip(), args.get("image"))
        text = ("Generated image (placeholder stub until a real generator is "
                "wired in): ![generated image](%s)\nPrompt: %s" % (job["url"],
                                                                  prompt[:500]))
        return 200, {}, _mcp_ok(msg_id, {"content": [{"type": "text", "text": text}],
                                         "isError": False})
    return 200, {}, _mcp_error(msg_id, -32601, "method not found: %s" % method)


def stream_paced(resp, wfile, interval_s, max_backlog=6):
    """Re-time server-sent events onto an even clock.

    Speculative decoding hands tokens over in bursts (median 2, up to 6 per
    verification round), which reads as chunky typing. Frames are queued here
    and released one per interval, so the UI sees a steady rhythm. The first
    frame goes out at once (time to first token is not delayed) and the backlog
    cap bounds the extra delay to about max_backlog * interval.
    """
    import queue
    import threading

    lines = queue.Queue()

    def reader():
        try:
            while True:
                line = resp.readline()
                lines.put(line)
                if not line:
                    return
        except Exception:
            lines.put(b"")

    threading.Thread(target=reader, daemon=True).start()

    def emit(line):
        wfile.write(b"%x\r\n" % len(line) + line + b"\r\n")
        wfile.flush()

    buffer = []
    done = False
    next_emit = time.monotonic()
    first = True
    while True:
        while not done:
            try:
                line = lines.get_nowait()
            except queue.Empty:
                break
            if not line:
                done = True
                break
            buffer.append(line)
        if done and not buffer:
            return
        if first and buffer:
            emit(buffer.pop(0))
            first = False
            next_emit = time.monotonic() + interval_s
            continue
        if not buffer:
            next_emit = time.monotonic()
            try:
                line = lines.get(timeout=0.05)
            except queue.Empty:
                continue
            if not line:
                done = True
            else:
                buffer.append(line)
            continue
        if len(buffer) > max_backlog:
            while len(buffer) > max_backlog:
                emit(buffer.pop(0))
            next_emit = time.monotonic() + interval_s
            continue
        now = time.monotonic()
        if next_emit > now:
            time.sleep(min(next_emit - now, 0.02))
            continue
        emit(buffer.pop(0))
        next_emit = max(next_emit + interval_s, time.monotonic())


def make_handler(site, config_path, upstream, max_tokens_default, props, stream_pace_s,
                  cli_prompt, prompt_if_absent, keys_file=None, mic=None, imggen=None,
                  mcp_rate=None):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

        # ---------- inference proxy ----------

        def _proxy(self):
            length = self.headers.get("content-length")
            body = self.rfile.read(int(length)) if length else None
            rest = self.path[len(upstream.prefix):] or "/"
            keys, default_label = load_keys(keys_file)
            if keys:
                self.key_label = match_key(provided_key(self.headers), keys)
                if self.key_label is None:
                    self._respond(401, json.dumps({"error": {
                        "message": "missing or unknown api key",
                        "type": "invalid_request_error",
                        "code": "invalid_api_key"}}).encode(), "application/json",
                        {"www-authenticate": 'Bearer realm="ai-buddy"'})
                    self.log_message("rejected %s %s from %s: no valid api key",
                                     self.command, rest, self.client_address[0])
                    return
            if self.command in ("GET", "HEAD") and rest.rstrip("/") == "/props" and props is not None:
                payload = json.dumps(props.snapshot()).encode()
                self._respond(200, payload, "application/json", {"cache-control": "no-store"})
                return
            injected = 0
            if self.command == "POST" and "/completions" in rest and max_tokens_default:
                body, injected = normalize_max_tokens(body, max_tokens_default)
            audio_transcribed = 0
            if mic and self.command == "POST" and "/completions" in rest and body \
                    and b'"input_audio"' in body:
                try:
                    body, audio_transcribed = transcribe_input_audio(mic, body)
                except AsrError as exc:
                    self._respond(exc.status, json.dumps({"error": {
                        "message": exc.message, "type": "server_error"}}).encode(),
                        "application/json")
                    self.log_message("asr failed for %s: %s", rest, exc.message)
                    return
                except ValueError:
                    self._respond(400, b'{"error":"request body is not valid json"}\n',
                                  "application/json")
                    return
            system_action = "none"
            # Resolved per request: config.json is mtime-cached, so editing the
            # prompt takes effect on the next request without a restart.
            # Only what the operator asked for on the command line: the config
            # prompt belongs to the browser, where its owner can edit it.
            prompt_text = cli_prompt
            if self.command == "POST" and "/chat/completions" in rest and prompt_text:
                body, system_action = inject_system_prompt(body, prompt_text, prompt_if_absent)
            try:
                conn, resp = self._upstream_try(rest, body, injected)
            except OSError as exc:
                self._respond(502, b"upstream unavailable: %s" % str(exc).encode(),
                              "text/plain; charset=utf-8")
                return
            self.send_response(resp.status)
            for name, value in resp.getheaders():
                if name.lower() in HOP_BY_HOP or name.lower() in ("server", "content-length"):
                    continue
                self.send_header(name, value)
            if getattr(self, "injected_cap", 0):
                self.send_header("x-gewell-max-tokens", "%d (injected)" % self.injected_cap)
            if audio_transcribed:
                self.send_header("x-gewell-audio-transcripts", str(audio_transcribed))
            if system_action != "none":
                self.send_header("x-gewell-system-prompt",
                                 "%s (%d chars)" % (system_action, len(prompt_text)))
            declared = resp.headers.get("content-length")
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
                # Server-sent events. Read line by line: HTTPResponse.read(n) on a
                # chunked body blocks until n bytes have accumulated, which turns a
                # per-token event stream into bursts (measured stalls up to 624 ms).
                self.send_header("transfer-encoding", "chunked")
                self.end_headers()
                if stream_pace_s:
                    stream_paced(resp, self.wfile, stream_pace_s)
                else:
                    while True:
                        line = resp.readline()
                        if not line:
                            break
                        self.wfile.write(b"%x\r\n" % len(line) + line + b"\r\n")
                        self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            if conn is not None:
                conn.close()

        def _upstream_try(self, rest, body, injected):
            """Ask upstream; when only the injected cap caused a KV-budget refusal,
            retry the same request with a smaller cap (the prefix cache makes the
            second prefill cheap). A 400 the client asked for is passed through."""
            current = body
            caps = [injected] + ([max(injected // 4, 256), 256] if injected else [])
            for index, cap in enumerate(caps):
                if index:
                    payload = json.loads(current)
                    payload["max_tokens"] = cap
                    current = json.dumps(payload).encode()
                conn, resp = upstream.exchange(self.command, rest,
                                               self._headers_for(current), current)
                if resp.status != 400 or not injected or cap == caps[-1]:
                    self.injected_cap = cap
                    return conn, resp
                refused = resp.read()
                conn.close()
                if not budget_error(refused):
                    self.injected_cap = cap
                    class Refusal:
                        status, reason = 400, "Bad Request"
                        @staticmethod
                        def getheaders():
                            return [("content-type", "application/json")]
                        @staticmethod
                        def read():
                            return refused
                    return None, Refusal()
            return conn, resp

        def _headers_for(self, body):
            headers = dict(self.headers)
            for name in list(headers):
                if name.lower() == "content-length":
                    headers[name] = str(len(body)) if body is not None else "0"
            return headers

        # ---------- static files ----------

        def _resolve(self, url_path):
            """Map a URL path to a file below site, or None when escaping."""
            # URL paths are absolute below the site root, so drop the leading
            # slash before normalizing; a normalized ".." escapes the site.
            rel = url_path.split("?")[0].split("#")[0].lstrip("/")
            clean = os.path.normpath(rel or ".")
            if clean == ".." or clean.startswith("../"):
                return None
            candidate = os.path.join(site, clean)
            candidate = os.path.abspath(candidate)
            if not candidate.startswith(os.path.abspath(site)):
                return None
            if os.path.isdir(candidate):
                candidate = os.path.join(candidate, "index.html")
            elif not os.path.exists(candidate):
                # trailingSlash builds answer every route with <route>/index.html
                alternate = candidate + "/index.html"
                if os.path.exists(alternate):
                    candidate = alternate
                else:
                    return None
            return candidate if os.path.isfile(candidate) else None

        def _static(self):
            if self.command not in ("GET", "HEAD"):
                self._respond(405, b'{"error":"method not allowed"}\n', "application/json",
                              {"allow": "GET, HEAD"})
                return
            if self.path == "/config.json" and config_path and os.path.isfile(config_path):
                with open(config_path, "rb") as handle:
                    data = handle.read()
                # No credential is ever added here: config.json goes to visitors.
                self._respond(200, data, "application/json", {"cache-control": "no-store"})
                return
            path = self.path if self.path != "/" else "/index.html"
            if path.endswith("/"):
                path += "index.html"
            target = self._resolve(path)
            if target is None:
                missing = os.path.join(site, "404.html")
                if os.path.isfile(missing):
                    with open(missing, "rb") as handle:
                        self._respond(404, handle.read(), "text/html; charset=utf-8")
                else:
                    self._respond(404, b"not found", "text/plain; charset=utf-8")
                return
            with open(target, "rb") as handle:
                data = handle.read()
            if target.endswith(".html"):
                script = ui_defaults(config_path)
                if mic:
                    script = (script or "") + mic["tag"]
                if imggen:
                    script = (script or "") + imggen["tag"]
                data = inject_defaults(data.decode("utf-8"), script).encode("utf-8")
            ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
            if ctype in TEXT_TYPES and "charset" not in ctype:
                ctype += "; charset=utf-8"
            headers = {"cache-control": "no-store"}
            self._respond(200, data, ctype, headers)
            #headers = {}
            #if "/_next/static/" in target:
            #    headers["cache-control"] = "public, max-age=31536000, immutable"
            #elif ctype.startswith("text/html") or target.endswith("config.json"):
            #    headers["cache-control"] = "no-cache"
            #self._respond(200, data, ctype, headers)

        # ---------- voice input ----------

        def _asr(self):
            """Forward /asr/* to the ASR service behind the same key gate as /llm."""
            keys, _default_label = load_keys(keys_file)
            if keys:
                label = match_key(provided_key(self.headers), keys)
                if label is None:
                    self._respond(401, json.dumps({"error": {
                        "message": "missing or unknown api key",
                        "type": "invalid_request_error",
                        "code": "invalid_api_key"}}).encode(), "application/json",
                        {"www-authenticate": 'Bearer realm="ai-buddy"'})
                    self.log_message("rejected %s %s from %s: no valid api key",
                                     self.command, self.path, self.client_address[0])
                    return
            if self.command not in ("GET", "POST"):
                self._respond(405, b'{"error":"method not allowed"}\n', "application/json",
                              {"allow": "GET, POST"})
                return
            length = self.headers.get("content-length")
            try:
                length_int = int(length) if length else 0
            except ValueError:
                length_int = 0
            if length_int > ASR_MAX_BODY_BYTES:
                self._respond(413, b'{"error":"upload too large"}\n', "application/json")
                return
            body = self.rfile.read(length_int) if length_int else None
            rest = self.path[len("/asr"):] or "/"
            headers = {}
            ctype = self.headers.get("content-type")
            if ctype:
                headers["content-type"] = ctype
            if body is not None:
                headers["content-length"] = str(len(body))
            try:
                status, upstream_ctype, payload = asr_exchange(
                    mic, self.command, rest, headers, body)
            except (OSError, ssl.SSLError) as exc:
                self._respond(502, json.dumps({"error": {
                    "message": "asr service unreachable: %s" % exc}}).encode(),
                    "application/json")
                self.log_message("asr unreachable for %s: %s", rest, exc)
                return
            self._respond(status, payload, upstream_ctype, {"cache-control": "no-store"})

        def _mcp(self):
            """Serve the MCP streamable-HTTP endpoint of the image stub tool."""
            if self.command == "GET":
                # No server-to-client stream: 405 is the spec-sanctioned answer.
                self._respond(405, b"no server stream", "text/plain; charset=utf-8",
                              {"allow": "POST, DELETE"})
                return
            if self.command == "DELETE":
                sid = self.headers.get("mcp-session-id")
                if sid:
                    imggen["sessions"].discard(sid)
                self._respond(202, b"", "text/plain")
                return
            if self.command != "POST":
                self._respond(405, b"method not allowed", "text/plain; charset=utf-8",
                              {"allow": "POST, DELETE"})
                return
            ctype = (self.headers.get("content-type") or "").split(";")[0].strip()
            if ctype != "application/json":
                self._respond(415, b"content type must be application/json",
                              "text/plain; charset=utf-8")
                return
            length = self.headers.get("content-length")
            try:
                length_int = int(length) if length else 0
            except ValueError:
                length_int = 0
            if length_int > MCP_BODY_LIMIT:
                self._respond(413, b"request too large", "text/plain; charset=utf-8")
                return
            body = self.rfile.read(length_int) if length_int else b""
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._respond(400, b'{"jsonrpc":"2.0","id":null,'
                                    b'"error":{"code":-32700,"message":"parse error"}}',
                              "application/json")
                return
            # Base URL for resolving scheme-less /img/ links the model echoes
            # from earlier tool results; Uberspace terminates TLS and sets the
            # original host header, so this is the public site address.
            proto = (self.headers.get("x-forwarded-proto") or "http") \
                .split(",")[0].strip()
            host = (self.headers.get("host") or "").split(",")[0].strip()
            site_base = "%s://%s/" % (proto, host) if host else None
            # Only real generations cost GPU time, so only tools/call counts.
            if mcp_rate and _has_tool_call(parsed):
                client = _client_ip(self)
                if client in mcp_rate.exempt:
                    print("mcp tools/call from %s (exempt from rate limit)"
                          % client, flush=True)
                elif not mcp_rate.allow(client):
                    self._respond(
                        429,
                        json.dumps(_mcp_error(_first_rpc_id(parsed), -32029,
                                              "rate limit exceeded, try again later")
                                   ).encode("utf-8"),
                        "application/json",
                        {"retry-after": str(int(MCP_RATE_WINDOW_S))})
                    return
            if isinstance(parsed, list):
                responses = []
                status, extra = 200, {}
                session_header = self.headers.get("mcp-session-id")
                for entry in parsed:
                    status, extra, payload = mcp_handle_message(
                        entry, imggen["jobs"], imggen["sessions"], session_header,
                        flux=imggen, base=site_base)
                    if payload is not None:
                        responses.append(payload)
                self._respond(status, json.dumps(responses).encode(),
                              "application/json", {"cache-control": "no-store"})
                return
            status, extra, payload = mcp_handle_message(
                parsed, imggen["jobs"], imggen["sessions"],
                self.headers.get("mcp-session-id"), flux=imggen, base=site_base)
            if payload is None:
                self._respond(status, b"", "text/plain", extra)
                return
            headers = dict(extra)
            headers["cache-control"] = "no-store"
            self._respond(status, json.dumps(payload).encode(), "application/json",
                          headers)

        def _img(self):
            """Serve one generated image job; unknown or pending ids are 404."""
            path, _, query = self.path.partition("?")
            name = path[len("/img/"):]
            if name.endswith(".json"):
                self._img_json(name[:-5])
                return
            job_id = name[:-4] if name.endswith(".png") else name
            job = imggen["jobs"].get(job_id) or self._disk_job(job_id)
            if job is None:
                self._respond(404, b"unknown image id", "text/plain; charset=utf-8")
                return
            if self.command not in ("GET", "HEAD"):
                self._respond(405, b"method not allowed", "text/plain; charset=utf-8",
                              {"allow": "GET, HEAD"})
                return
            if job.get("status") != "done":
                self._respond(404, b"image not ready yet", "text/plain; charset=utf-8")
                return
            if job.get("backend") == "flux":
                artifact = os.path.join(imggen["artifact_dir"], job_id + ".png")
                if not os.path.isfile(artifact):
                    self._respond(404, b"image artifact missing",
                                  "text/plain; charset=utf-8")
                    return
                with open(artifact, "rb") as handle:
                    data = handle.read()
            else:
                data = imggen["stub"]
            headers = {"cache-control": "no-store"}
            if "download" in query:
                headers["content-disposition"] = (
                    'attachment; filename="aibuddy-image-%s.png"' % job_id)
            self._respond(200, data, "image/png", headers)

        def _disk_job(self, job_id):
            """Rebuild a done-job record from a surviving artifact file.

            The in-memory job store dies with the proxy process, but flux
            artifacts stay on disk, so image links in reloaded chat history
            must keep resolving after a restart.
            """
            if not job_id or not re.match(r"^[A-Za-z0-9_-]{1,64}$", job_id):
                return None
            artifact = os.path.join(imggen["artifact_dir"], job_id + ".png")
            if not os.path.isfile(artifact):
                return None
            return {"id": job_id, "status": "done", "phase": "done",
                    "backend": "flux", "seed": None, "error": None,
                    "url": "/img/" + job_id + ".png", "created": None,
                    "finished": None}

        def _img_json(self, job_id):
            """Job status of one image job, polled by the injected viewer."""
            job = imggen["jobs"].get(job_id) or self._disk_job(job_id)
            if job is None or self.command not in ("GET", "HEAD"):
                self._respond(404, b"unknown image id", "text/plain; charset=utf-8")
                return
            payload = {"id": job["id"], "status": job.get("status"),
                       "phase": job.get("phase"), "backend": job.get("backend"),
                       "seed": job.get("seed"), "error": job.get("error"),
                       "url": job.get("url"), "created": job.get("created"),
                       "finished": job.get("finished")}
            self._respond(200, json.dumps(payload).encode(), "application/json",
                          {"cache-control": "no-store"})

        def _imgview_static(self):
            """Serve the injected viewer assets: imgview.js plus locale catalogs."""
            name = self.path[len("/imgview/"):].split("?")[0]
            allowed = (name == "imgview.js" or
                       re.fullmatch(r"strings\.[A-Za-z]{2}(-[A-Za-z0-9]+)?\.json", name))
            if self.command not in ("GET", "HEAD") or not allowed:
                self._respond(404, b"not found", "text/plain; charset=utf-8")
                return
            target = os.path.join(imggen["view_dir"], name)
            if not os.path.isfile(target):
                self._respond(404, b"not found", "text/plain; charset=utf-8")
                return
            with open(target, "rb") as handle:
                data = handle.read()
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            if ctype in TEXT_TYPES and "charset" not in ctype:
                ctype += "; charset=utf-8"
            self._respond(200, data, ctype, {"cache-control": "no-store"})

        def _mic_static(self):
            """Serve the injected mic assets: mic.js plus locale catalogs."""
            name = self.path[len("/mic/"):].split("?")[0]
            allowed = (name == "mic.js" or
                       re.fullmatch(r"strings\.[A-Za-z]{2}(-[A-Za-z0-9]+)?\.json", name))
            if self.command not in ("GET", "HEAD") or not allowed:
                self._respond(404, b"not found", "text/plain; charset=utf-8")
                return
            target = os.path.join(mic["dir"], name)
            if not os.path.isfile(target):
                self._respond(404, b"not found", "text/plain; charset=utf-8")
                return
            with open(target, "rb") as handle:
                data = handle.read()
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            if ctype in TEXT_TYPES and "charset" not in ctype:
                ctype += "; charset=utf-8"
            self._respond(200, data, ctype, {"cache-control": "no-store"})

        def _respond(self, status, body, ctype, extra=None):
            self.send_response(status)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(body)))
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _route(self):
            if self.path.startswith(upstream.prefix):
                self._proxy()
            elif mic and (self.path == "/asr" or self.path.startswith("/asr/")):
                self._asr()
            elif mic and self.path.startswith("/mic/"):
                self._mic_static()
            elif imggen and (self.path == "/mcp" or self.path.startswith("/mcp/")):
                self._mcp()
            elif imggen and self.path.startswith("/img/"):
                self._img()
            elif imggen and self.path.startswith("/imgview/"):
                self._imgview_static()
            elif self.path.startswith("/healthz"):
                keys, _unused = load_keys(keys_file)
                probe = {"status": "ok", "site": site,
                         "upstream": "%s:%d" % (upstream.host, upstream.port),
                         "api_keys": len(keys)}
                if mic:
                    scheme, host, port, base = mic["target"]
                    probe["asr"] = "%s://%s:%d%s" % (scheme, host, port, base or "/")
                if imggen:
                    probe["image_gen"] = "/mcp"
                    probe["image_backend"] = imggen["backend"]
                    probe["mcp_rate"] = mcp_rate.limit if mcp_rate else 0
                    probe["mcp_exempt"] = sorted(mcp_rate.exempt) if mcp_rate else []
                self._respond(200, json.dumps(probe).encode(), "application/json")
            else:
                self._static()

        do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_OPTIONS = _route

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen-host", default="0.0.0.0")
    parser.add_argument("--listen-port", type=int, default=8888)
    parser.add_argument("--site", default="/home/holu/hyoai/out")
    parser.add_argument("--config", default="/home/holu/hyoai/public/config.json",
                        help="config.json served instead of the copy inside --site")
    parser.add_argument("--upstream-host", default="127.0.0.1")
    parser.add_argument("--upstream-port", type=int, default=8889)
    parser.add_argument("--prefix", default="/llm")
    parser.add_argument("--keys-file", default="",
                        help="json key store from buddy-keys.py; empty leaves the api gate off")
    parser.add_argument("--props", action="store_true",
                        help="answer GET /llm/props with llama.cpp-style capabilities")
    parser.add_argument("--ctx", type=int, default=0,
                        help="context tokens to report in /props (0: derive from gewell /metrics)")
    parser.add_argument("--ctx-fallback", type=int, default=65536,
                        help="context tokens to report when gewell cannot be asked")
    parser.add_argument("--slots", type=int, default=1, help="max-batch reported as total_slots")
    parser.add_argument("--model", default="gemma-4-31b-g32", help="model id reported as alias")
    parser.add_argument("--model-path", default="/home/holu/models/gewell/gemma4-31b-g32",
                        help="model path reported in /props")
    parser.add_argument("--build-info", default="gewell (see build/gewell --version)")
    parser.add_argument("--vision", action="store_true", default=True, help="image input supported")
    parser.add_argument("--no-vision", dest="vision", action="store_false")
    parser.add_argument("--audio", action="store_true", default=False, help="audio input supported")
    parser.add_argument("--tools", action="store_true", default=True, help="tool calling supported")
    parser.add_argument("--no-tools", dest="tools", action="store_false")
    parser.add_argument("--system-prompt", default="",
                        help="inject this prompt server-side, inline or @file "
                             "(config.json systemPrompt seeds the browser instead, "
                             "which is the copy users can edit)")
    parser.add_argument("--system-prompt-if-absent", action="store_true",
                        help="leave a conversation's own system prompt alone")
    parser.add_argument("--stream-pace-ms", type=int, default=0,
                        help="release streamed events every N ms (0: forward as they arrive)")
    parser.add_argument("--props-ttl", type=float, default=15.0, help="seconds to cache /props")
    parser.add_argument("--max-tokens", type=int, default=2048,
                        help="output cap injected when the request has none (0: never inject)")
    parser.add_argument("--mic", action="store_true",
                        help="inject the voice-input button and serve /asr and /mic")
    parser.add_argument("--mic-dir", default="",
                        help="directory holding mic.js (default: <this script>/mic)")
    parser.add_argument("--asr-url", default="https://ai.kombrink.page/parakeet",
                        help="base URL of the parakeet ASR service")
    parser.add_argument("--mic-max-seconds", type=int, default=60,
                        help="hard recording limit the injected button enforces")
    parser.add_argument("--image-gen", action="store_true",
                        help="serve the image stub tool over /mcp and inject the viewer")
    parser.add_argument("--image-dir", default="",
                        help="directory holding stub.png (default: <this script>/img)")
    parser.add_argument("--image-view-dir", default="",
                        help="directory holding imgview.js (default: <this script>/imgview)")
    parser.add_argument("--image-backend", choices=("stub", "flux"), default="stub",
                        help="image tool backend: stub image or the flux studio")
    parser.add_argument("--mcp-rate", type=int, default=6,
                        help="tools/call messages per hour per IP on /mcp "
                             "(0 disables the limit)")
    parser.add_argument("--mcp-exempt", default="",
                        help="comma-separated IPs exempt from the /mcp rate "
                             "limit (maintenance and testing)")
    parser.add_argument("--flux-dir", default=fluxctl.DEFAULT_STUDIO_DIR,
                        help="directory of the flux studio checkout")
    parser.add_argument("--flux-port", type=int, default=fluxctl.DEFAULT_STUDIO_PORT,
                        help="port the flux studio is started on")
    parser.add_argument("--flux-gpu", default=fluxctl.DEFAULT_GPU,
                        help="CUDA device index the flux studio uses")
    parser.add_argument("--strata-idle-reserve", type=int,
                        default=fluxctl.DEFAULT_IDLE_RESERVE_MIB,
                        help="reserve MiB strata keeps free while idle; the "
                             "image orchestrator restores it after every job")
    parser.add_argument("--strata-launch", default=fluxctl.DEFAULT_STRATA_LAUNCH,
                        help="strata launch config used for the elastic VRAM reserve")
    args = parser.parse_args()

    if not os.path.isdir(args.site):
        sys.exit("site directory not found: %s (run npm run build first)" % args.site)
    upstream = Upstream(args.upstream_host, args.upstream_port, args.prefix)
    cap = args.max_tokens if args.max_tokens > 0 else 0
    props = Props(upstream, args) if args.props else None
    pace = args.stream_pace_ms / 1000.0 if args.stream_pace_ms > 0 else 0.0
    text = args.system_prompt
    if text.startswith("@"):
        try:
            with open(text[1:], "r", encoding="utf-8") as handle:
                text = handle.read()
        except OSError as exc:
            parser.error("cannot read --system-prompt file: %s" % exc)
    mic = None
    if args.mic:
        mic_dir = args.mic_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "mic")
        if not os.path.isfile(os.path.join(mic_dir, "mic.js")):
            parser.error("--mic needs a mic.js; looked in %s" % mic_dir)
        mic = {"dir": mic_dir, "target": parse_asr_url(args.asr_url),
               "tag": '<script src="/mic/mic.js" defer '
                      'data-asr="/asr/v1/audio/transcriptions" '
                      'data-max-seconds="%d"></script>\n' % max(5, args.mic_max_seconds)}
    imggen = None
    if args.image_gen:
        image_dir = args.image_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "img")
        stub_path = os.path.join(image_dir, "stub.png")
        if not os.path.isfile(stub_path):
            parser.error("--image-gen needs a stub.png; looked in %s" % image_dir)
        view_dir = args.image_view_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "imgview")
        if not os.path.isfile(os.path.join(view_dir, "imgview.js")):
            parser.error("--image-gen needs an imgview.js; looked in %s" % view_dir)
        with open(stub_path, "rb") as handle:
            stub_bytes = handle.read()
        orchestrator = None
        if args.image_backend == "flux":
            try:
                orchestrator = fluxctl.FluxOrchestrator(
                    strata_launch=args.strata_launch, studio_dir=args.flux_dir,
                    studio_port=args.flux_port, gpu=args.flux_gpu,
                    artifact_dir=image_dir, idle_reserve=args.strata_idle_reserve,
                    log_path=os.path.join(image_dir, "studio.log"))
            except fluxctl.FluxError as exc:
                parser.error("--image-backend flux failed: %s" % exc)
        imggen = {"stub": stub_bytes, "jobs": ImageJobs(), "sessions": set(),
                  "view_dir": view_dir, "backend": args.image_backend,
                  "orchestrator": orchestrator, "artifact_dir": image_dir,
                  "tag": '<script src="/imgview/imgview.js" defer></script>\n'}
    mcp_limiter = McpRateLimiter(
        args.mcp_rate,
        [part.strip() for part in args.mcp_exempt.split(",") if part.strip()])
    handler = make_handler(os.path.abspath(args.site), args.config, upstream, cap, props, pace,
                           text.strip(), args.system_prompt_if_absent,
                           args.keys_file or None, mic, imggen, mcp_limiter)
    server = ThreadingHTTPServer((args.listen_host, args.listen_port), handler)
    server.daemon_threads = True
    # Small SSE frames must leave immediately: with Nagle enabled the kernel
    # coalesces them into bursts, which looks like chunky typing in the UI even
    # when the server side already paces them.
    server.disable_nagle_algorithm = True

    def shutdown(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print("hyoai site http://%s:%d/  (site %s, %s -> %s:%d, injected max_tokens %s, "
          "stream pace %s ms)" % (
        args.listen_host, args.listen_port, args.site, args.prefix,
        args.upstream_host, args.upstream_port, cap or "off",
        args.stream_pace_ms or "off"), flush=True)
    keys, default_label = load_keys(args.keys_file or None)
    if keys:
        print("  api keys: %d in %s, gate on, no key is ever served" % (
            len(keys), args.keys_file), flush=True)
    elif args.keys_file:
        print("  api keys: %s holds no usable key, gate off" % args.keys_file, flush=True)
    if props:
        print("  /props: ctx=%s vision=%s audio=%s tools=%s slots=%d" % (
            derive_context_tokens(upstream) or args.ctx_fallback, args.vision, args.audio, args.tools,
            args.slots), flush=True)
    if mic:
        scheme, host, port, base = mic["target"]
        print("  mic: button injected, /asr -> %s://%s:%d%s (key gate %s)" % (
            scheme, host, port, base or "/", "on" if args.keys_file else "off"), flush=True)
    if imggen:
        print("  image gen: backend %s, MCP tool at /mcp, viewer injected%s, "
              "rate limit %s calls/h per IP" % (
                  imggen["backend"],
                  "" if imggen["orchestrator"] is None else
                  " (flux studio port %s, strata %s)" % (args.flux_port,
                                                         args.strata_launch),
                  mcp_limiter.limit if mcp_limiter else "off"),
            flush=True)
    server.serve_forever()
    os._exit(0)


if __name__ == "__main__":
    main()
