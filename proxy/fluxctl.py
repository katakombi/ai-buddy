"""VRAM orchestration for the flux image generation backend.

The strata LLM server holds most of the GPU 0 memory. It was started with
--vram-elastic, which exposes POST /v1/vram: a JSON body {"reserve_mib": N}
makes strata keep N MiB of VRAM free for other programs between requests and
take it back later (the expert cache shrinks and grows in segments). The flux
studio needs about 8-10 GiB free for one image, so the orchestrator here
shrinks strata before a job, starts the studio, runs the job, stops the
studio and restores the strata reserve afterwards - always, on every error
path.

Stdlib only, like the rest of the proxy.
"""

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid

DEFAULT_STRATA_LAUNCH = os.path.expanduser(
    "~/.local/state/strata/launch/qwen4-35b-moe-ud-iq4_xs-256k.json")
DEFAULT_STUDIO_DIR = "/home/holu/flux3-klein/flux3-klein-studio"
DEFAULT_STUDIO_PORT = 7866
DEFAULT_GPU = "0"

# VRAM the studio needs for one image (8 GiB allocator limit plus headroom).
FREE_TARGET_MIB = 10240
IDLE_TIMEOUT_S = 90
HEALTH_TIMEOUT_S = 300
JOB_TIMEOUT_S = 600
# Reserve strata should keep free while no image job runs; the orchestrator
# restores this value after every job so a shrunken reserve self-heals.
DEFAULT_IDLE_RESERVE_MIB = 512
STUDIO_GRACE_S = 15
POLL_S = 2.0


class FluxError(Exception):
    """An orchestration step failed; the message is safe to show."""


def _request(url, method="GET", headers=None, data=None, timeout=15):
    """One HTTP request; returns (status, body bytes) without raising on error.

    Connection failures come back as status 0 so polling loops can retry.
    """
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
        return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc).encode("utf-8")


def load_strata(launch_path):
    """Read host, port and api key from a strata launch config."""
    try:
        with open(launch_path, "r", encoding="utf-8") as handle:
            cfg = json.load(handle)
        host = str(cfg.get("host", "127.0.0.1")).replace("0.0.0.0", "127.0.0.1")
        return {
            "base": "http://%s:%s" % (host, cfg.get("port", 8890)),
            "key": str(cfg.get("api_key", "")),
        }
    except (OSError, ValueError) as exc:
        raise FluxError("cannot read strata launch config: %s" % exc)


def strata_metrics(strata):
    """Current engine metrics, or None when the server does not answer."""
    headers = {"Authorization": "Bearer " + strata["key"]}
    status, body = _request(strata["base"] + "/metrics", headers=headers)
    if status != 200:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError:
        return None


def _vram_view(strata):
    """(reserve_mib, free_mib) of the elastic VRAM, or None.

    strata 0.1.78 reports flat engine.vram_elastic / engine.vram_free_mib
    and no longer exposes the reserve in /metrics (reserve_mib then comes
    back as None); older builds nested both values under engine.vram.
    """
    metrics = strata_metrics(strata)
    if not metrics:
        return None
    engine = metrics.get("engine", {})
    nested = engine.get("vram") or {}
    reserve = nested.get("reserve_mib")
    free = engine.get("vram_free_mib")
    if free is None:
        free = nested.get("vram_free_mib")
    return reserve, free


def wait_idle(strata, timeout_s=IDLE_TIMEOUT_S):
    """Wait until strata serves no request; True when it went idle."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        metrics = strata_metrics(strata)
        if metrics and metrics.get("live", {}).get("state", "idle") in ("idle", "", None):
            return True
        time.sleep(3)
    return False


def vram_set_reserve(strata, reserve_mib):
    """Set the VRAM strata keeps free for other programs.

    @returns the parsed strata response; strata 0.1.78 echoes the applied
    reserve_mib and vram_free_mib in it (empty dict when the body is not JSON)
    """
    headers = {
        "Authorization": "Bearer " + strata["key"],
        "Content-Type": "application/json",
    }
    body = json.dumps({"reserve_mib": int(reserve_mib)}).encode("utf-8")
    status, resp_body = _request(strata["base"] + "/v1/vram", method="POST",
                                 headers=headers, data=body)
    if status != 200:
        raise FluxError("strata refused the VRAM reserve change (HTTP %s)" % status)
    try:
        return json.loads(resp_body.decode("utf-8"))
    except ValueError:
        return {}


def ensure_free(strata, target_mib=FREE_TARGET_MIB):
    """Shrink strata until at least target_mib is free.

    reserve_mib is the VRAM strata leaves free for other programs, so the
    request is an absolute target plus a margin; the achieved free VRAM tracks
    the reserve within a few hundred MiB, and the loop widens the margin when
    a round falls short.
    """
    if not wait_idle(strata):
        raise FluxError("strata is busy and did not go idle in time")
    view = _vram_view(strata)
    if view is None or view[1] is None:
        raise FluxError("strata metrics unreadable, cannot orchestrate VRAM")
    if view[1] >= target_mib:
        return
    for attempt in range(6):
        vram_set_reserve(strata, target_mib + 1024 * (attempt + 1))
        time.sleep(3)
        view = _vram_view(strata)
        if view is None:
            raise FluxError("strata metrics unreadable after the reserve change")
        if view[1] >= target_mib:
            return
    raise FluxError("strata could not free %s MiB (free now: %s MiB)"
                    % (target_mib, view[1]))


def _log(message):
    """One orchestrator line in the proxy log, which otherwise stays silent."""
    print("fluxctl: %s" % message, flush=True)


def restore_reserve(strata, original_reserve):
    """Give the VRAM back to strata and verify the change actually landed.

    strata once answered HTTP 200 for a reserve change without applying it,
    so a bare 200 is not enough: verify the applied reserve from the POST
    response (strata 0.1.78 echoes reserve_mib and no longer exposes it in
    /metrics) or from the metrics on older builds, re-issuing the POST a few
    times, and wait for idle first so a streaming request cannot swallow the
    change.

    @returns True once the applied reserve matches the requested value
    """
    wait_idle(strata, timeout_s=90)
    view = _vram_view(strata)
    if view and view[0] is not None and view[0] == original_reserve:
        _log("reserve already at %s MiB (free %s MiB)" % (view[0], view[1]))
        return True
    for attempt in range(6):
        try:
            resp = vram_set_reserve(strata, original_reserve)
        except FluxError as exc:
            _log("restore attempt %d refused: %s" % (attempt + 1, exc))
            time.sleep(3)
            continue
        if resp.get("reserve_mib") == original_reserve:
            _log("reserve restored to %s MiB (free %s MiB)"
                 % (original_reserve, resp.get("vram_free_mib")))
            return True
        view = _vram_view(strata)
        if view and view[0] == original_reserve:
            _log("reserve restored to %s MiB (free %s MiB)"
                 % (original_reserve, view[1]))
            return True
        time.sleep(3)
    view = _vram_view(strata)
    _log("WARNING: reserve NOT restored, strata still at %s MiB (want %s, free %s)"
         % (view[0] if view and view[0] is not None else "?", original_reserve,
            view[1] if view and view[1] is not None else "?"))
    return False


def studio_start(studio_dir, port, gpu=DEFAULT_GPU, log_path=None):
    """Start the flux studio server as a subprocess on the given port."""
    run_sh = os.path.join(studio_dir, "run.sh")
    if not os.path.exists(run_sh):
        raise FluxError("studio run.sh not found at %s" % run_sh)
    env = dict(os.environ)
    env["KLEIN_HOST"] = "127.0.0.1"
    env["KLEIN_PORT"] = str(port)
    env["CUDA_VISIBLE_DEVICES"] = str(gpu)
    env["TOKENIZERS_PARALLELISM"] = "false"
    log = open(log_path, "ab") if log_path else subprocess.DEVNULL
    proc = subprocess.Popen([run_sh], cwd=studio_dir, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    return proc


def studio_base(port):
    return "http://127.0.0.1:%s" % port


def studio_wait_health(base, timeout_s=HEALTH_TIMEOUT_S, proc=None):
    """Wait until the studio server answers /api/health."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            raise FluxError("studio process exited early (code %s)" % proc.returncode)
        status, _ = _request(base + "/api/health", timeout=5)
        if status == 200:
            return True
        time.sleep(3)
    raise FluxError("studio did not become healthy in time")


def _multipart(fields, files):
    """Build a multipart/form-data body; fields are strings, files are (name, filename, bytes, type)."""
    boundary = "aibuddyflux" + uuid.uuid4().hex
    out = []
    for name, value in fields.items():
        out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                    % (boundary, name, value)).encode("utf-8"))
    for name, filename, data, ctype in files:
        out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
                    "Content-Type: %s\r\n\r\n" % (boundary, name, filename, ctype)).encode("utf-8"))
        out.append(data)
        out.append(b"\r\n")
    out.append(("--%s--\r\n" % boundary).encode("utf-8"))
    body = b"".join(out)
    return body, "multipart/form-data; boundary=" + boundary


def studio_generate(base, prompt, width, height, steps=16, image_bytes=None,
                    image_filename="input.png", image_type="image/png"):
    """Start a generation job; returns the studio job id."""
    fields = {
        "prompt": prompt,
        "width": str(width),
        "height": str(height),
        "steps": str(steps),
    }
    files = []
    if image_bytes:
        files.append(("image", image_filename, image_bytes, image_type))
    body, ctype = _multipart(fields, files)
    status, payload = _request(base + "/api/generate", method="POST",
                               headers={"Content-Type": ctype}, data=body,
                               timeout=60)
    if status not in (200, 201, 202):
        raise FluxError("studio generate failed (HTTP %s): %s"
                        % (status, payload[:200].decode("utf-8", "replace")))
    try:
        return json.loads(payload.decode("utf-8"))["id"]
    except (ValueError, KeyError):
        raise FluxError("studio generate returned no job id")


def studio_job(base, job_id):
    """Current state of one studio job."""
    status, payload = _request(base + "/api/jobs/%s" % job_id, timeout=10)
    if status != 200:
        raise FluxError("studio job unreadable (HTTP %s)" % status)
    return json.loads(payload.decode("utf-8"))


def studio_download(base, image_url):
    """Download the finished image bytes from a studio image_url."""
    if image_url.startswith("/"):
        image_url = base + image_url
    status, payload = _request(image_url, timeout=60)
    if status != 200:
        raise FluxError("studio image download failed (HTTP %s)" % status)
    return payload


def studio_stop(proc):
    """Stop the studio subprocess, escalating to kill after the grace period."""
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    deadline = time.time() + STUDIO_GRACE_S
    while time.time() < deadline and proc.poll() is None:
        time.sleep(1)
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=10)


def clamp_size(width, height):
    """Clamp a requested size to what the studio accepts (multiples of 32)."""
    def one(value, fallback):
        value = int(value) if value else fallback
        value = max(256, min(2688, value))
        return value // 32 * 32
    w, h = one(width, 1024), one(height, 1024)
    while w * h > 2048 * 2048:
        if w >= h:
            w -= 32
        else:
            h -= 32
    return w, h


class FluxOrchestrator:
    """Runs one image job at a time through the whole VRAM dance."""

    def __init__(self, strata_launch=DEFAULT_STRATA_LAUNCH,
                 studio_dir=DEFAULT_STUDIO_DIR, studio_port=DEFAULT_STUDIO_PORT,
                 gpu=DEFAULT_GPU, artifact_dir=None, log_path=None,
                 idle_reserve=DEFAULT_IDLE_RESERVE_MIB):
        self.idle_reserve = idle_reserve
        self.strata = load_strata(strata_launch)
        self.studio_dir = studio_dir
        self.studio_port = studio_port
        self.gpu = gpu
        self.artifact_dir = artifact_dir
        self.log_path = log_path
        self._lock = threading.Lock()

    def busy(self):
        return self._lock.locked()

    def run(self, job, prompt, width, height, image_bytes=None,
            image_filename="input.png", image_type="image/png"):
        """Drive one job to done or failed; updates the job dict in place."""
        if not self._lock.acquire(blocking=False):
            job["status"] = "failed"
            job["phase"] = "failed"
            job["error"] = "another image job is already running"
            job["finished"] = time.time()
            return job
        proc = None
        original_reserve = None
        try:
            job["phase"] = "idle_wait"
            if not wait_idle(self.strata):
                raise FluxError("strata is busy and did not go idle in time")
            job["phase"] = "shrink"
            view = _vram_view(self.strata)
            original_reserve = view[0] if view else None
            _log("job %s: original reserve %s MiB, free %s MiB"
                 % (job["id"], original_reserve, view[1] if view else "?"))
            ensure_free(self.strata)
            job["phase"] = "start"
            proc = studio_start(self.studio_dir, self.studio_port, self.gpu,
                                log_path=self.log_path)
            studio_wait_health(studio_base(self.studio_port), proc=proc)
            job["phase"] = "generate"
            w, h = clamp_size(width, height)
            studio_job_id = studio_generate(studio_base(self.studio_port), prompt,
                                             w, h, image_bytes=image_bytes,
                                             image_filename=image_filename,
                                             image_type=image_type)
            job["studio_job"] = studio_job_id
            state = self._wait_studio_job(studio_job_id)
            if state.get("status") != "done":
                raise FluxError("studio job ended as %s: %s"
                                % (state.get("status"), state.get("message", "")))
            job["seed"] = state.get("seed")
            job["phase"] = "copy"
            image_bytes_out = studio_download(studio_base(self.studio_port),
                                              state.get("image_url") or "")
            if not self.artifact_dir:
                raise FluxError("no artifact directory configured")
            path = os.path.join(self.artifact_dir, job["id"] + ".png")
            with open(path, "wb") as handle:
                handle.write(image_bytes_out)
            job["status"] = "done"
            job["phase"] = "done"
            job["url"] = "/img/%s.png" % job["id"]
            _log("job %s: image done" % job["id"])
        except FluxError as exc:
            job["status"] = "failed"
            job["phase"] = "failed"
            job["error"] = str(exc)
            _log("job %s failed: %s" % (job["id"], exc))
        except Exception as exc:  # never leave the job hanging
            job["status"] = "failed"
            job["phase"] = "failed"
            job["error"] = "unexpected orchestrator error: %s" % exc
        finally:
            if proc is not None:
                studio_stop(proc)
                # Let the studio process release its CUDA memory before
                # asking strata to grow the expert cache again.
                time.sleep(2)
            # Always restore the configured idle reserve, even when the
            # running strata does not report its current reserve (0.1.78
            # dropped reserve_mib from /metrics) or the job failed early.
            job["phase"] = "restore"
            if original_reserve is not None and original_reserve != self.idle_reserve:
                _log("job %s: inherited reserve %s MiB differs from the "
                     "configured idle %s MiB, restoring the configured one"
                     % (job["id"], original_reserve, self.idle_reserve))
            try:
                if not restore_reserve(self.strata, self.idle_reserve):
                    job["restore_applied"] = False
            except FluxError as exc:
                job["error"] = (job.get("error") or "") + " | " + str(exc)
            job["finished"] = time.time()
            self._lock.release()
        return job

    def _wait_studio_job(self, studio_job_id):
        """Poll one studio job until done, error or the job timeout."""
        base = studio_base(self.studio_port)
        deadline = time.time() + JOB_TIMEOUT_S
        last = {}
        while time.time() < deadline:
            last = studio_job(base, studio_job_id)
            if last.get("status") in ("done", "error", "cancelled"):
                return last
            time.sleep(POLL_S)
        raise FluxError("studio job timed out after %s s (last status: %s)"
                        % (JOB_TIMEOUT_S, last.get("status", "?")))