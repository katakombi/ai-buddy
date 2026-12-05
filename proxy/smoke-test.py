#!/usr/bin/env python3
"""End-to-end checks for the gewell + hyoai-serve.py deployment.

Every check talks to the running stack, so this is the fastest way to tell a
broken deployment apart from a misread log. Run it after every restart, after
pulling new scripts, and after moving to another card.

    ./smoke-test.py
    ./smoke-test.py --ui http://192.168.0.37:8888 --image ~/Pictures/test.jpg

Checks marked "info" never fail the run; they report what the stack says.
Exit code is 0 when every hard check passed.
"""

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

RESULTS = []
AUTH = {}          # filled from --key / AI_BUDDY_KEY, sent on every proxied call


def record(name, ok, detail, hard=True):
    RESULTS.append((name, ok, detail, hard))
    flag = "ok  " if ok else ("FAIL" if hard else "note")
    print(f"[{flag}] {name}: {detail}", flush=True)


def served_seed(html):
    """Decode the payload of the defaults script the proxy injects, or None.

    The script carries its settings as a JSON string inside a JSON string, so
    matching text by hand is a trap; decoding once and comparing values is not.
    """
    for block in re.findall(r"<script>(.*?)</script>", html, re.S):
        match = re.search(r"JSON\.parse\((.*?)\),ls=window", block, re.S)
        if match and "localStorage" in block:
            try:
                return json.loads(json.loads(match.group(1)))
            except ValueError:
                return None
    return None


def raw_text(url):
    """GET a body as text (html, config.json) without any api key."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=20) as resp:
            return resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        return "error %s" % exc


def _anonymous(url):
    """GET without the AUTH headers, to prove the gate really turns requests away."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=15) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def http_json(url, payload=None, timeout=120):
    """POST payload (or GET) and return (parsed_body, headers, status)."""
    if payload is None:
        req = urllib.request.Request(url, headers=dict(AUTH))
    else:
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(),
            headers={"content-type": "application/json", **AUTH})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode())
            return body, dict(resp.headers), resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            return json.loads(raw), dict(exc.headers), exc.code
        except json.JSONDecodeError:
            return {"raw": raw}, dict(exc.headers), exc.code


def raw_get(url, headers=None, timeout=20):
    """GET returning (status, headers, body bytes); network errors give status 0."""
    req = urllib.request.Request(url, headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()
    except (urllib.error.URLError, OSError) as exc:
        return 0, {}, str(exc).encode()


def post_multipart(url, filename, data, headers=None, timeout=120):
    """POST one file as multipart form data; return (status, body bytes)."""
    boundary = b"aibuddySmokeBoundary7f3a9c"
    parts = [b"--" + boundary + b"\r\n",
             b'Content-Disposition: form-data; name="response_format"\r\n\r\njson\r\n',
             b"--" + boundary + b"\r\n",
             ('Content-Disposition: form-data; name="file"; filename="%s"\r\n' % filename).encode(),
             b"Content-Type: application/octet-stream\r\n\r\n",
             data + b"\r\n",
             b"--" + boundary + b"--\r\n"]
    body = b"".join(parts)
    hdrs = {"content-type": "multipart/form-data; boundary=" + boundary.decode(),
            "content-length": str(len(body))}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc).encode()


def stream_once(url, payload, timeout=180):
    """Collect one SSE stream; return (content_deltas, finish, usage, seconds)."""
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"content-type": "application/json", **AUTH})
    start = time.time()
    deltas, finish, usage, reasoning = 0, None, None, 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode(errors="replace").strip()
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if chunk == "[DONE]":
                break
            obj = json.loads(chunk)
            usage = obj.get("usage") or usage
            for choice in obj.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    deltas += 1
                if delta.get("reasoning_content"):
                    reasoning += 1
                finish = choice.get("finish_reason") or finish
    return deltas, finish, usage, reasoning, time.time() - start


def main():
    ap = argparse.ArgumentParser(description="smoke test the local stack")
    ap.add_argument("--api", default="http://127.0.0.1:8889", help="gewell base url")
    ap.add_argument("--ui", default="http://127.0.0.1:8888", help="hyoai-serve.py base url")
    ap.add_argument("--model", default="gemma-4-31b-g32")
    ap.add_argument("--image", default=os.path.expanduser("~/a.jpg"),
                    help="image file for the vision check, skipped when missing")
    ap.add_argument("--audio", default=os.path.expanduser("~/a.wav"),
                    help="audio file for the ASR check, skipped when missing")
    ap.add_argument("--quick", action="store_true", help="skip vision and long prompt")
    ap.add_argument("--key", default=os.environ.get("AI_BUDDY_KEY", ""),
                    help="api key accepted by the proxy (default: $AI_BUDDY_KEY)")
    args = ap.parse_args()

    if args.key:
        AUTH["authorization"] = "Bearer " + args.key

    # Values of the live key store, to prove none of them is ever served.
    secret_values = []
    store = os.path.join(os.path.dirname(os.path.abspath(args.ui and __file__)),
                         "..", "auth", "keys.json")
    try:
        with open(os.path.abspath(store), encoding="utf-8") as handle:
            secret_values = [e.get("value") or "" for e in json.load(handle).get("keys", [])]
    except (OSError, ValueError):
        pass

    # ---- reachability ------------------------------------------------------
    body, _, status = http_json(f"{args.api}/health", timeout=10)
    record("gewell /health", status == 200 and body.get("status") == "ok",
           f"http {status} status={body.get('status')}")

    body, _, status = http_json(f"{args.api}/v1/models", timeout=10)
    ids = [m.get("id") for m in body.get("data", [])]
    record("gewell /v1/models", args.model in ids, f"available {ids}")

    body, _, status = http_json(f"{args.ui}/healthz", timeout=10)
    record("proxy /healthz", status == 200, f"http {status} {body}")
    mic_probe = body if isinstance(body, dict) else {}

    # ---- the proxy api gate ------------------------------------------------
    status = _anonymous(f"{args.ui}/llm/v1/models")
    if status == 401:
        record("api gate on", bool(AUTH), "anonymous request -> 401 as intended",
               hard=bool(AUTH))
        if not AUTH:
            print("     (no key given: pass --key or set AI_BUDDY_KEY to test the model calls)")
            print("\n%d checks, 0 failed (model calls skipped without a key)" % len(RESULTS))
            return 0
    else:
        record("api gate off", True, "anonymous request -> http %d, no keys file loaded" % status,
               hard=False)

    # The site is public, so it must not carry a credential to strangers.
    raw_cfg = ""
    try:
        with urllib.request.urlopen(f"{args.ui}/config.json", timeout=15) as resp:
            raw_cfg = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        raw_cfg = "error %s" % exc
    leaked = [v for v in secret_values if v and v in raw_cfg]
    cfg = json.loads(raw_cfg) if raw_cfg.startswith("{") else {}
    keys_in_cfg = [m.get("apiKey") for m in (cfg.get("models") or [])]
    record("no credential is served with the site", not leaked and not any(keys_in_cfg),
           "config.json: apiKey fields %s, known key values found: %d"
           % ([k for k in keys_in_cfg if k] or "none", len(leaked)))

    # ---- plain chat, both ways --------------------------------------------
    body, headers, status = http_json(
        f"{args.api}/v1/chat/completions",
        {"model": args.model, "temperature": 0.6, "top_k": 40, "max_tokens": 16,
         "messages": [{"role": "user", "content": "Name one colour."}]}, timeout=120)
    ok = status == 200 and bool((body.get("choices") or [{}])[0].get("message", {}).get("content"))
    record("chat direct", ok, f"http {status} completion={(body.get('usage') or {}).get('completion_tokens')}")

    deltas, finish, usage, reasoning, secs = stream_once(
        f"{args.ui}/llm/v1/chat/completions",
        {"model": args.model, "stream": True, "temperature": 0.6, "top_k": 40,
         "max_tokens": 40, "stream_options": {"include_usage": True},
         "messages": [{"role": "user", "content": "Count from one to ten, one per line."}]})
    record("chat through proxy (streaming)", deltas >= 10 and usage is not None,
           f"{deltas} deltas finish={finish} usage={ (usage or {}).get('completion_tokens') } in {secs:.1f}s")

    # ---- proxy injections --------------------------------------------------
    # max_tokens <= 0 is what HyoAI sends for "unlimited"; the proxy replaces it
    # with its own cap. The instruction keeps the answer short so the check is
    # cheap even though the cap is high.
    body, headers, status = http_json(
        f"{args.ui}/llm/v1/chat/completions",
        {"model": args.model, "temperature": 0, "max_tokens": -1,
         "messages": [{"role": "user", "content": "Answer with exactly one word: ready"}]},
        timeout=120)
    cap = headers.get("x-gewell-max-tokens")
    prompt_hdr = headers.get("x-gewell-system-prompt")
    record("proxy injects output cap", bool(cap), f"x-gewell-max-tokens={cap}")
    # The system prompt belongs to the browser now, so a request without one
    # must reach the model untouched, or a user's edited prompt would be useless.
    record("no hidden system prompt on the wire", prompt_hdr is None,
           "x-gewell-system-prompt=%s" % prompt_hdr)

    # ---- defaults the proxy seeds into the browser -------------------------
    served = raw_text(f"{args.ui}/")
    cfg = json.loads(raw_text(f"{args.ui}/config.json"))
    seeded_prompt = (cfg.get("systemPrompt") or "").strip()
    seed = served_seed(served)
    if seeded_prompt:
        record("system prompt is seeded to the UI",
               bool(seed) and seed.get("prompt") == seeded_prompt,
               "seed script in html, prompt %d chars" % len(seed.get("prompt", ""))
               if seed else "no seed script in the served html")
    else:
        record("system prompt is seeded to the UI", seed is None or not seed.get("prompt"),
               "config.json declares no prompt, so no seed script is expected")

    # Tool defaults: the switch is a config.json root key, the per-tool policy
    # can only reach the browser as a seed, so check both halves.
    ui = cfg.get("uiDefaults") or {}
    want_policy = (ui.get("tools") or {}).get("policies") or {}
    if want_policy:
        record("tool policy is seeded to the UI", bool(seed) and seed.get("toolPolicies") == want_policy,
               "policy %s in seed script" % json.dumps((seed or {}).get("toolPolicies")))
    else:
        record("tool policy is seeded to the UI", seed is None or not seed.get("toolPolicies"),
               "no policy declared")
    enabled = (cfg.get("tools") or {}).get("enabledByDefault")
    record("tools default to on", enabled is True, "config.json tools.enabledByDefault=%s" % enabled)

    # The generation is a root key: a forced pass covers the system prompt too,
    # and HYOAI keeps that prompt at the root as well.
    declared_version = cfg.get("seedVersion")
    if declared_version is not None:
        got_version = (seed or {}).get("version")
        record("seed generation is published", got_version == str(declared_version),
               "config.json %s, payload %s" % (declared_version, got_version))
    else:
        record("seed generation is published", (seed or {}).get("version") is None,
               "config.json declares no seedVersion")

    want_sampling = (ui or {}).get("sampling") or {}
    want_penalties = (ui or {}).get("penalties") or {}
    if want_sampling or want_penalties:
        got = (seed or {}).get("seedSettings") or {}
        record("sampling defaults are seeded to the UI",
               got.get("sampling") == want_sampling and got.get("penalties") == want_penalties,
               "sampling=%s penalties=%s" % (json.dumps(got.get("sampling")),
                                             json.dumps(got.get("penalties"))))
        # The wire names differ (topK becomes top_k) and one endpoint rejects
        # what another accepts, so send the whole set and require a reply.
        body, _, status = http_json(
            f"{args.ui}/llm/v1/chat/completions",
            {"model": args.model, "max_tokens": 8,
             "messages": [{"role": "user", "content": "Reply with exactly OK."}],
             "temperature": want_sampling.get("temperature", 0.6),
             "top_p": want_sampling.get("topP", 0.95),
             "top_k": want_sampling.get("topK", 20),
             "min_p": want_sampling.get("minP", 0),
             "repeat_penalty": want_penalties.get("repeatPenalty", 1),
             "presence_penalty": want_penalties.get("presencePenalty", 0),
             "frequency_penalty": want_penalties.get("frequencyPenalty", 0)}, timeout=90)
        answer = ((body.get("choices") or [{}])[0].get("message") or {}).get("content")
        record("endpoint takes the sampling set", status == 200 and bool(answer),
               "http %s, antwort %r" % (status, (answer or "").strip()[:20]))
    else:
        record("sampling defaults are seeded to the UI", not (seed or {}).get("seedSettings"),
               "no sampling declared")

    # ---- capabilities the UI reads ----------------------------------------
    body, _, status = http_json(f"{args.ui}/llm/props", timeout=15)
    n_ctx = ((body.get("default_generation_settings") or {}).get("n_ctx")) or 0
    record("proxy /llm/props", status == 200 and n_ctx > 1000,
           f"n_ctx={n_ctx} slots={body.get('total_slots')} vision={(body.get('modalities') or {}).get('vision')}")

    # cross-check n_ctx against the KV gauges gewell publishes
    with urllib.request.urlopen(f"{args.api}/metrics", timeout=15) as resp:
        metrics = resp.read().decode()
    cap_bytes = None
    for line in metrics.splitlines():
        if line.startswith("gewell:kv_cache_capacity_bytes") and 'tier="gpu"' in line:
            cap_bytes = int(float(line.split()[-1]))
    if cap_bytes:
        derived = ((cap_bytes - 445_648_000) // 26_240) // 256 * 256
        record("n_ctx matches KV gauges", abs(derived - n_ctx) <= 256,
               f"derived={derived} reported={n_ctx}", hard=False)

    # ---- voice input --------------------------------------------------------
    if not mic_probe.get("asr"):
        record("voice input", True, "proxy runs without --mic (HYOA_MIC=0)", hard=False)
    else:
        status, _headers, data = raw_get(f"{args.ui}/mic/mic.js")
        record("mic.js is served", status == 200 and b"mediaDevices" in data,
               f"http {status} {len(data)} bytes")
        # The locale catalog is public like the script itself (no key needed).
        status, _headers, data = raw_get(f"{args.ui}/mic/strings.de.json")
        record("mic locale catalog is served", status == 200 and b"Sprachaufnahme" in data,
               f"http {status} {len(data)} bytes")
        status, _headers, _data = raw_get(f"{args.ui}/asr/health")
        record("asr gate turns anonymous away", status == 401,
               f"http {status}", hard=bool(AUTH))
        if AUTH:
            status, _headers, data = raw_get(f"{args.ui}/asr/health", AUTH, timeout=30)
            ready = b'"ready":true' in data.replace(b" ", b"")
            record("asr health passes through", status == 200 and ready,
                   f"http {status} {data[:80]!r}")
            audio_path = os.path.expanduser(args.audio)
            if os.path.exists(audio_path):
                with open(audio_path, "rb") as fh:
                    wav = fh.read()
                status, data = post_multipart(
                    f"{args.ui}/asr/v1/audio/transcriptions", "smoke.wav", wav,
                    AUTH, timeout=120)
                text = ""
                if status == 200:
                    try:
                        text = json.loads(data.decode()).get("text", "")
                    except ValueError:
                        pass
                record("asr transcription round-trip", status == 200 and bool(text.strip()),
                       f"http {status} text={text.strip()[:60]!r}")
            else:
                record("asr transcription round-trip", False,
                       f"skipped, no audio file at {audio_path}", hard=False)

    # ---- image generation (stub tool over MCP) -----------------------------
    if not mic_probe.get("image_gen"):
        record("image gen", True, "proxy runs without --image-gen", hard=False)
    else:
        def mcp_post(payload, session=None):
            headers = {"content-type": "application/json"}
            if session:
                headers["mcp-session-id"] = session
            req = urllib.request.Request(
                f"{args.ui}/mcp", data=json.dumps(payload).encode(),
                headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return resp.status, dict(resp.headers), resp.read()
            except urllib.error.HTTPError as exc:
                return exc.code, dict(exc.headers or {}), exc.read()

        status, headers, _data = mcp_post({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "smoke", "version": "0"}}})
        session = headers.get("mcp-session-id") or headers.get("Mcp-Session-Id")
        record("mcp initialize", status == 200 and bool(session),
               f"http {status} session={bool(session)}")
        status, _headers, data = mcp_post(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session)
        names = []
        if status == 200:
            try:
                names = [t.get("name") for t in json.loads(data.decode())
                         .get("result", {}).get("tools", [])]
            except ValueError:
                pass
        record("mcp lists generate_image", status == 200 and "generate_image" in names,
               f"http {status} tools={names}")
        status, _headers, data = mcp_post(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "generate_image",
                        "arguments": {"prompt": "smoke test image"}}}, session)
        job_url = ""
        if status == 200:
            try:
                text = json.loads(data.decode())["result"]["content"][0]["text"]
                job_url = re.search(r"/img/[^\)\s]+", text).group(0)
            except (ValueError, AttributeError):
                pass
        record("mcp tool call returns image link", bool(job_url),
               f"http {status} link={job_url}")
        if job_url:
            job_id = job_url.rsplit("/", 1)[-1]
            if job_id.endswith(".png"):
                job_id = job_id[:-4]
            status, _headers, data = raw_get(f"{args.ui}/img/{job_id}.json")
            job_status, backend = "", ""
            if status == 200:
                try:
                    payload = json.loads(data.decode())
                    job_status = payload.get("status", "")
                    backend = payload.get("backend", "")
                except ValueError:
                    pass
            record("image job status route", status == 200 and
                   job_status in ("done", "pending") and backend in ("stub", "flux"),
                   f"http {status} status={job_status} backend={backend}")
            if job_status == "done":
                status, _headers, data = raw_get(f"{args.ui}{job_url}")
                record("image served", status == 200 and
                       data[:8] == b"\x89PNG\r\n\x1a\n",
                       f"http {status} {len(data)} bytes")
                req = urllib.request.Request(f"{args.ui}{job_url}?download=1",
                                             method="HEAD")
                disposition = ""
                try:
                    with urllib.request.urlopen(req, timeout=20) as resp:
                        disposition = resp.headers.get("content-disposition", "")
                except urllib.error.HTTPError as exc:
                    disposition = (exc.headers or {}).get("content-disposition", "")
                record("image downloadable", "attachment" in disposition,
                       f"disposition={disposition!r}")
            elif backend == "flux":
                # The flux backend answers the tool call with a pending job; the
                # image only appears once the orchestration finished.
                record("flux job pending", job_status == "pending",
                       f"status={job_status}", hard=False)
                status, _headers, _data = raw_get(f"{args.ui}{job_url}")
                record("flux image 404 while pending", status == 404,
                       f"http {status}", hard=False)
        status, _headers, data = raw_get(f"{args.ui}/imgview/imgview.js")
        record("viewer script served", status == 200 and b"aib-img-overlay" in data,
               f"http {status}")
        status, _headers, _data = raw_get(f"{args.ui}/img/nope-0000.png")
        record("unknown image id is 404", status == 404, f"http {status}")

    # ---- reasoning and tools ----------------------------------------------
    body, _, status = http_json(
        f"{args.api}/v1/chat/completions",
        {"model": args.model, "reasoning_effort": "high", "max_tokens": 400,
         "messages": [{"role": "user", "content": "Which is heavier, a kilogram of steel or a kilogram of feathers?"}]},
        timeout=180)
    msg = (body.get("choices") or [{}])[0].get("message", {})
    reasoning_chars = len(msg.get("reasoning_content") or "")
    record("reasoning_effort works", reasoning_chars > 0,
           f"reasoning_chars={reasoning_chars} completion={(body.get('usage') or {}).get('completion_tokens')}")

    body, _, status = http_json(
        f"{args.api}/v1/chat/completions",
        # Greedy and roomy: with tool_choice required the model still likes to
        # write a sentence first, and a tight cap then ends the turn on length
        # instead of on the call the check is about.
        {"model": args.model, "temperature": 0, "max_tokens": 400,
         "messages": [{"role": "user", "content": "Call the current_time tool with timezone Europe/Berlin."}],
         "tools": [{"type": "function", "function": {
             "name": "current_time", "description": "Current time in a timezone",
             "parameters": {"type": "object", "properties": {
                 "timezone": {"type": "string", "description": "IANA timezone"}}}}}],
         "tool_choice": "required"}, timeout=120)
    choice = (body.get("choices") or [{}])[0]
    finish = choice.get("finish_reason")
    calls = choice.get("message", {}).get("tool_calls") or []
    names = [((c.get("function") or {}).get("name")) for c in calls]
    record("tool calling round-trips", finish == "tool_calls" and bool(names),
           f"finish_reason={finish} calls={names or 'keine'} "
           f"completion={(body.get('usage') or {}).get('completion_tokens')}")

    if not args.quick:
        # ---- vision --------------------------------------------------------
        path = os.path.expanduser(args.image)
        if os.path.exists(path):
            with open(path, "rb") as fh:
                data = base64.b64encode(fh.read()).decode()
            mime = "image/jpeg" if path.lower().endswith((".jpg", ".jpeg")) else "image/png"
            body, _, status = http_json(
                f"{args.ui}/llm/v1/chat/completions",
                {"model": args.model, "max_tokens": 64, "temperature": 0.2, "top_k": 40,
                 "messages": [{"role": "user", "content": [
                     {"type": "text", "text": "Describe this image in one sentence."},
                     {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}]}]},
                timeout=180)
            usage = body.get("usage") or {}
            record("image request through proxy", status == 200 and usage.get("prompt_tokens", 0) > 200,
                   f"http {status} prompt={usage.get('prompt_tokens')}")
        else:
            record("image request", False, f"skipped, no file at {path}", hard=False)

        # ---- long context --------------------------------------------------
        para = ("The quick brown fox jumps over the lazy dog while the GPU keeps its KV pages warm. ")
        text = para * 240
        t0 = time.time()
        body, _, status = http_json(
            f"{args.api}/v1/chat/completions",
            {"model": args.model, "max_tokens": 24, "temperature": 0,
             "messages": [{"role": "user", "content": text + "\nHow many paragraphs were above?"}]},
            timeout=300)
        usage = body.get("usage") or {}
        pt = usage.get("prompt_tokens", 0)
        secs = time.time() - t0
        rate = pt / secs if pt else 0
        cached = ((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
        fresh = pt - cached
        # A cached prefix makes the rate meaningless, so report the uncached part.
        record("long prompt prefills", status == 200 and pt > 3500,
               f"prompt={pt} cached={cached} in {secs:.1f}s "
               f"({'cache hit' if not fresh else f'~{fresh/secs:.0f} t/s uncached'})")

    failed = [n for n, ok, _, hard in RESULTS if hard and not ok]
    print(f"\n{len(RESULTS)} checks, {len(failed)} failed")
    if failed:
        for name in failed:
            print(f"  failed: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
