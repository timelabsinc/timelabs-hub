#!/usr/bin/env python3
"""Image-generation backends for Labs Renders.

One interface, several backends, chosen per job and per what is actually paid
for. Nothing here renders a watch from a parts library — that is the
compositor's job (`studio_compose.py`) and it stays separate. These engines
take an instruction plus zero or more input images and return a new image.

Backends, in the order they are worth trying:

  hf_space  Hugging Face Spaces over the public Gradio API. Free. Works from
            this box with no credentials at all for the fast models; the
            edit models need a free HF token because the anonymous ZeroGPU
            quota is only a couple of minutes a day. Set HF_TOKEN in
            /root/ops-dashboard/.env to lift that.
  fal       fal.ai, pay per image, best quality and no queue. Needs FAL_KEY.
  codex     gpt-image-2 through the ChatGPT OAuth already on this box (the
            same login Command uses for vision). No API key, but it runs an
            agent loop, so it is slower and less predictable than the others.

Every engine returns {"path": ..., "engine": ..., "model": ..., "seconds": ...}
or raises EngineError. Callers should treat a failure as "try the next one",
never as fatal.
"""
import base64
import json
import mimetypes
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ENV_FILE = "/root/ops-dashboard/.env"
OUT_ROOT = "/root/ops-dashboard/data/studio-renders/generated"
HTTP_TIMEOUT = 480
MAX_INPUT_BYTES = 8 * 1024 * 1024


class EngineError(RuntimeError):
    """A backend could not produce an image. The caller may try another."""


def _env(name, default=""):
    """Read a key from the process env, falling back to the ops .env file."""
    val = os.getenv(name)
    if val:
        return val.strip()
    try:
        with open(ENV_FILE) as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, raw = line.partition("=")
                if key.strip() == name:
                    return raw.strip().strip('"').strip("'")
    except OSError:
        pass
    return default


def _data_uri(path):
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as fh:
        raw = fh.read()
    if len(raw) > MAX_INPUT_BYTES:
        raise EngineError(f"{os.path.basename(path)} is over 8 MB")
    return f"data:{mime};base64," + base64.b64encode(raw).decode()


def _out_path(prefix="gen"):
    """Reserve a path without creating the file.

    mkstemp would create an empty placeholder, and an empty placeholder makes
    "did a file appear" always true — which is exactly how a 0-byte render
    got recorded as a success the first time this ran.
    """
    day = time.strftime("%Y%m%d")
    folder = os.path.join(OUT_ROOT, day)
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"{prefix}-{time.strftime('%H%M%S')}-"
                                f"{base64.urlsafe_b64encode(os.urandom(6)).decode().rstrip('=')}.png")


MIN_IMAGE_BYTES = 1024

# Magic bytes for the formats a backend may legitimately hand back.
_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"RIFF", b"GIF8")


def _validate_image(path, label="the backend"):
    """Fail loudly unless `path` is a real, non-trivial image file.

    Every engine runs through this. A backend that reports success and writes
    nothing is the failure mode that looks most like success, so it is checked
    rather than trusted.
    """
    if not path or not os.path.exists(path):
        raise EngineError(f"{label} wrote no file")
    size = os.path.getsize(path)
    if size < MIN_IMAGE_BYTES:
        _discard(path)
        raise EngineError(f"{label} wrote an empty or truncated image ({size} bytes)")
    with open(path, "rb") as fh:
        head = fh.read(12)
    if not any(head.startswith(m) for m in _MAGIC):
        _discard(path)
        raise EngineError(f"{label} wrote something that is not an image")
    return path


def _discard(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def _download(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": "labs-os/1.0"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        blob = resp.read()
    if len(blob) < MIN_IMAGE_BYTES:
        raise EngineError(f"the backend returned {len(blob)} bytes, not an image")
    tmp = path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(blob)
    os.replace(tmp, path)
    return path


# --- Hugging Face Spaces ---------------------------------------------------

# Space, endpoint, and how its arguments are ordered. Verified against each
# Space's own /gradio_api/info rather than assumed.
HF_SPACES = {
    "flux-kontext": {
        "host": "https://mcp-tools-flux-1-kontext-dev.hf.space",
        "endpoint": "/infer",
        "label": "FLUX.1 Kontext dev",
        "edits": True,
        # input_image, prompt, seed, randomize_seed, guidance_scale, steps
        "args": lambda prompt, imgs, opts: [
            {"path": None, "url": imgs[0], "size": None, "orig_name": "input.png",
             "mime_type": "image/png", "is_stream": False,
             "meta": {"_type": "gradio.FileData"}},
            prompt, 0, True, opts.get("guidance", 3.0), opts.get("steps", 28),
        ],
    },
    "qwen-edit": {
        "host": "https://prithivMLmods-qwen-image-edit-2509-loras-fast.hf.space",
        "endpoint": "/edit_image",
        "label": "Qwen Image Edit 2509",
        "edits": True,
        # image_b64, prompt, lora_adapter, seed, randomize_seed, guidance, steps
        "args": lambda prompt, imgs, opts: [
            imgs[0], prompt, opts.get("lora", "None"), 0, True,
            opts.get("guidance", 3.0), opts.get("steps", 20),
        ],
    },
    "flux-schnell": {
        "host": "https://evalstate-flux1-schnell.hf.space",
        "endpoint": "/infer",
        "label": "FLUX.1 schnell",
        "edits": False,
        # prompt, seed, randomize_seed, width, height, steps
        "args": lambda prompt, imgs, opts: [
            prompt, 0, True, opts.get("width", 1024), opts.get("height", 1024),
            opts.get("steps", 4),
        ],
    },
}


def hf_available():
    return True  # the fast Spaces answer anonymously; edits may hit quota


def hf_has_token():
    return bool(_env("HF_TOKEN"))


def generate_hf(prompt, images=None, space="flux-kontext", opts=None,
                out_path=None):
    """Call a Hugging Face Space over its Gradio queue API."""
    spec = HF_SPACES.get(space)
    if not spec:
        raise EngineError(f"unknown Space {space!r}")
    images = images or []
    if spec["edits"] and not images:
        raise EngineError(f"{spec['label']} edits an image, so it needs one")
    if not spec["edits"] and images:
        images = []  # a text-to-image Space would reject the extra argument

    payload = json.dumps({
        "data": spec["args"](prompt, [_data_uri(p) for p in images], opts or {})
    }).encode()

    headers = {"Content-Type": "application/json", "User-Agent": "labs-os/1.0"}
    token = _env("HF_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    started = time.time()
    url = spec["host"] + "/gradio_api/call" + spec["endpoint"]
    try:
        req = urllib.request.Request(url, data=payload, headers=headers)
        with urllib.request.urlopen(req, timeout=120) as resp:
            event_id = json.loads(resp.read().decode()).get("event_id")
    except urllib.error.HTTPError as exc:
        raise EngineError(f"{spec['label']} refused the request ({exc.code})")
    except OSError as exc:
        raise EngineError(f"could not reach {spec['label']}: {exc}")
    if not event_id:
        raise EngineError(f"{spec['label']} did not start the job")

    # The queue replies as a server-sent event stream: heartbeats until the
    # GPU frees up, then one complete or error event.
    result_url = f"{url}/{event_id}"
    try:
        req = urllib.request.Request(result_url, headers=headers)
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            event = None
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("event:"):
                    event = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and event in ("complete", "error"):
                    body = line.split(":", 1)[1].strip()
                    if event == "error":
                        raise EngineError(_hf_error_text(body, spec["label"]))
                    return _hf_result(body, spec, out_path, started)
    except urllib.error.HTTPError as exc:
        raise EngineError(f"{spec['label']} failed ({exc.code})")
    except OSError as exc:
        raise EngineError(f"lost the connection to {spec['label']}: {exc}")
    raise EngineError(f"{spec['label']} closed without returning an image")


def _hf_error_text(body, label):
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return f"{label} failed"
    if isinstance(data, dict):
        msg = str(data.get("error") or data.get("title") or "").strip()
        if "quota" in msg.lower():
            # Worth saying plainly: this one is fixed with a free token, not money.
            return (f"{label}: out of free GPU quota. A free Hugging Face token "
                    f"in .env as HF_TOKEN lifts this.")
        if msg:
            return f"{label}: {msg}"
    return f"{label} failed"


def _hf_result(body, spec, out_path, started):
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        raise EngineError(f"{spec['label']} returned unreadable output")
    url = None
    for item in (data if isinstance(data, list) else [data]):
        if isinstance(item, dict) and item.get("url"):
            url = item["url"]
            break
    if not url:
        raise EngineError(f"{spec['label']} returned no image")
    path = _download(url, out_path or _out_path("hf"))
    _validate_image(path, spec["label"])
    return {"path": path, "engine": "hf_space", "model": spec["label"],
            "seconds": round(time.time() - started, 1)}


# --- fal.ai ----------------------------------------------------------------

FAL_MODELS = {
    "edit-cheap":    ("fal-ai/gpt-image-1.5/edit", "GPT Image 1.5 edit", 16),
    "edit-faithful": ("fal-ai/nano-banana-pro/edit", "Nano Banana Pro edit", 2),
    "edit-many":     ("fal-ai/flux-2-pro/edit", "FLUX 2 Pro edit", 9),
    "text":          ("fal-ai/flux-2-pro", "FLUX 2 Pro", 0),
}


def fal_available():
    return bool(_env("FAL_KEY"))


def generate_fal(prompt, images=None, model="edit-cheap", opts=None,
                 out_path=None):
    key = _env("FAL_KEY")
    if not key:
        raise EngineError("no FAL_KEY set, so fal.ai is not available")
    entry = FAL_MODELS.get(model)
    if not entry:
        raise EngineError(f"unknown fal model {model!r}")
    endpoint, label, max_refs = entry
    images = (images or [])[:max_refs] if max_refs else []

    body = {"prompt": prompt}
    if images:
        body["image_urls"] = [_data_uri(p) for p in images]
    body.update(opts or {})

    started = time.time()
    req = urllib.request.Request(
        "https://fal.run/" + endpoint,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Key {key}"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise EngineError(f"{label} failed ({exc.code}): {detail}")
    except OSError as exc:
        raise EngineError(f"could not reach fal.ai: {exc}")

    urls = [i.get("url") for i in (data.get("images") or []) if i.get("url")]
    if not urls:
        raise EngineError(f"{label} returned no image")
    path = _download(urls[0], out_path or _out_path("fal"))
    _validate_image(path, label)
    return {"path": path, "engine": "fal", "model": label,
            "seconds": round(time.time() - started, 1)}


# --- Codex (ChatGPT OAuth) -------------------------------------------------

CODEX_BIN = "/usr/local/bin/codex"
CODEX_TIMEOUT = 420
CODEX_PROBE = "/root/ops-dashboard/data/.codex-imagegen-probe.json"


def _codex_probe():
    """What a real Codex image attempt last did, or None if never tried.

    The binary ships an image_gen tool and the agent will cheerfully say it
    has one, but on this account the actual call returns
    "image-generation tool unavailable". Asking the model is worthless here;
    only an attempt settles it, so the last attempt's verdict is cached.
    """
    try:
        with open(CODEX_PROBE) as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def _codex_remember(ok, note=""):
    try:
        os.makedirs(os.path.dirname(CODEX_PROBE), exist_ok=True)
        with open(CODEX_PROBE, "w") as fh:
            json.dump({"ok": bool(ok), "note": note[:300],
                       "checked": time.strftime("%Y-%m-%d %H:%M")}, fh)
    except OSError:
        pass


def codex_available():
    if not (os.path.exists(CODEX_BIN) and os.path.exists("/root/.codex/auth.json")):
        return False
    probe = _codex_probe()
    return True if probe is None else bool(probe.get("ok"))


def generate_codex(prompt, images=None, opts=None, out_path=None):
    """gpt-image-2 through the ChatGPT login already on this box.

    Two things bit on the first attempt and are worked around deliberately:

    `-i/--image` is variadic, so a prompt appended after it is swallowed as
    another image path. The prompt therefore goes in on stdin, which `codex
    exec` documents as the alternative.

    The sandbox only lets the agent write inside its working directory, so it
    saves there and this function moves the result out. Whatever it says it
    did is ignored; the file on disk is what counts.
    """
    if not codex_available():
        raise EngineError("the Codex CLI is not set up on this box")
    out_path = out_path or _out_path("codex")
    work = tempfile.mkdtemp(prefix="labs-codex-")
    started = time.time()
    target = os.path.join(work, "render.png")
    try:
        cmd = [CODEX_BIN, "exec", "--skip-git-repo-check",
               "-C", work, "--sandbox", "workspace-write"]
        for img in (images or [])[:8]:
            cmd += ["-i", img]
        instruction = (
            "Generate exactly one image with your image generation tool.\n\n"
            + prompt +
            f"\n\nSave it to {target}. Do nothing else: no other files, no "
            "other tools, no commentary. When it is saved, reply with just "
            "the word done.")
        proc = subprocess.run(cmd, input=instruction, capture_output=True,
                              text=True, timeout=CODEX_TIMEOUT)

        found = _codex_find_image(work, target, started)
        if not found:
            tail = (proc.stderr or proc.stdout or "").strip()[-300:]
            if "unavailable" in tail.lower() or "OPENAI_API_KEY" in tail:
                _codex_remember(False, "Codex has no usable image tool on this account")
            raise EngineError(f"Codex produced no image. {tail}")
        _validate_image(found, "Codex")
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        subprocess.run(["cp", found, out_path], capture_output=True, check=True)
        _validate_image(out_path, "Codex")
        _codex_remember(True)
        return {"path": out_path, "engine": "codex", "model": "gpt-image-2",
                "seconds": round(time.time() - started, 1)}
    except subprocess.TimeoutExpired:
        raise EngineError("Codex took too long and was stopped")
    finally:
        subprocess.run(["rm", "-rf", work], capture_output=True)


def _codex_find_image(work, target, since):
    """Locate whatever image the run actually produced.

    Checks the exact path asked for, then anything image-shaped written into
    the workspace, then the agent's own default output directory, newest
    first. The agent does not always save where it is told.
    """
    if os.path.exists(target) and os.path.getsize(target) >= MIN_IMAGE_BYTES:
        return target
    exts = (".png", ".jpg", ".jpeg", ".webp")
    candidates = []
    roots = [work, os.path.expanduser("~/.codex/generated_images")]
    for root in roots:
        if not os.path.isdir(root):
            continue
        for folder, _dirs, files in os.walk(root):
            for name in files:
                if not name.lower().endswith(exts):
                    continue
                path = os.path.join(folder, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                # Only files this run created, so an older generation in the
                # shared output directory is never picked up by mistake.
                if st.st_mtime >= since - 1 and st.st_size >= MIN_IMAGE_BYTES:
                    candidates.append((st.st_mtime, path))
    if not candidates:
        return None
    return max(candidates)[1]



# --- Google Gemini (AI Studio) ---------------------------------------------
#
# The one Schezan already uses by hand. An AI Studio key is free to create and
# has a real free tier, unlike Hugging Face's anonymous GPU pool which is worth
# about one image a day.
#
# Model names in this family move fast, so nothing is hardcoded: the engine
# asks the API which models it has and picks an image-capable one. A name
# baked in today is a 404 next quarter.

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_CACHE = "/root/ops-dashboard/data/.gemini-models.json"

# Preference order when several models can return an image. Substring match,
# most specific first. Checked against ai.google.dev pricing, Sept 2026:
#
#   gemini-3.1-flash-image       $0.067/image at 1K  — top of the blind-vote
#                                image-editing leaderboard, and its stated
#                                strength is subject consistency across
#                                multiple reference images, which is exactly
#                                the "same case, twelve dials" problem.
#   gemini-3.1-flash-lite-image  $0.034/image at 1K  — half price, for batches
#                                and throwaway iterations.
#   gemini-3-pro-image           $0.134/image at 1K  — only when 4K matters.
#
# Nothing in this family has an API free tier. gemini-2.5-flash-image did, and
# it shuts down on 2 October 2026, so it is deliberately ranked last: a key
# that still offers it must not quietly become the default.
GEMINI_PREFER = ("3.1-flash-image", "flash-image", "pro-image",
                 "flash-lite-image", "image")
GEMINI_DEPRECATED = ("2.5-flash-image", "2.0-flash-image")

# Rough per-image cost at 1K, for the cost line the UI shows.
GEMINI_COST = {
    "gemini-3.1-flash-image": 0.067,
    "gemini-3.1-flash-lite-image": 0.034,
    "gemini-3-pro-image": 0.134,
}


def gemini_key():
    return _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY")


def gemini_available():
    return bool(gemini_key())


def _gemini_call(path, payload=None, timeout=120):
    key = gemini_key()
    if not key:
        raise EngineError("no GEMINI_API_KEY set")
    url = f"{GEMINI_BASE}/{path}"
    url += ("&" if "?" in url else "?") + "key=" + urllib.parse.quote(key)
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json", "User-Agent": "labs-os/1.0"},
        method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise EngineError(f"Gemini returned {exc.code}: {detail}")
    except OSError as exc:
        raise EngineError(f"could not reach Gemini: {exc}")


def gemini_image_models(refresh=False):
    """Ask the API which of this key's models can return an image."""
    if not refresh:
        try:
            with open(GEMINI_CACHE) as fh:
                cached = json.load(fh)
            if cached.get("models"):
                return cached["models"]
        except (OSError, json.JSONDecodeError):
            pass

    data = _gemini_call("models")
    names = []
    for m in data.get("models") or []:
        name = (m.get("name") or "").split("/")[-1]
        if not name:
            continue
        blob = " ".join([
            name,
            m.get("displayName") or "",
            m.get("description") or "",
            " ".join(m.get("supportedGenerationMethods") or []),
        ]).lower()
        # Keep anything that both generates content and mentions images as an
        # output, then rank. Embedding and vision-input-only models are dropped
        # by the generateContent check plus the image hint.
        if "generatecontent" not in blob.replace(" ", ""):
            continue
        if "image" not in name.lower():
            continue
        names.append(name)

    def rank(n):
        low = n.lower()
        # A model on its way out is never the automatic choice.
        dead = any(d in low for d in GEMINI_DEPRECATED)
        for i, hint in enumerate(GEMINI_PREFER):
            if hint in low:
                return (1 if dead else 0, i, len(n))
        return (1 if dead else 0, len(GEMINI_PREFER), len(n))

    names.sort(key=rank)
    try:
        os.makedirs(os.path.dirname(GEMINI_CACHE), exist_ok=True)
        with open(GEMINI_CACHE, "w") as fh:
            json.dump({"models": names, "checked": time.strftime("%Y-%m-%d %H:%M")}, fh)
    except OSError:
        pass
    return names


def generate_gemini(prompt, images=None, model=None, opts=None, out_path=None):
    """Generate or edit an image with Gemini. Reference images are inline."""
    if not gemini_available():
        raise EngineError("no GEMINI_API_KEY set, so Gemini is not available")
    candidates = [model] if model else gemini_image_models()
    if not candidates:
        raise EngineError("this Gemini key has no image-capable model. "
                          "Check the key is from AI Studio and the account "
                          "has image generation enabled.")

    parts = [{"text": prompt}]
    for path in (images or [])[:6]:
        mime = mimetypes.guess_type(path)[0] or "image/png"
        with open(path, "rb") as fh:
            raw = fh.read()
        if len(raw) > MAX_INPUT_BYTES:
            raise EngineError(f"{os.path.basename(path)} is over 8 MB")
        parts.append({"inline_data": {"mime_type": mime,
                                      "data": base64.b64encode(raw).decode()}})

    body = {"contents": [{"role": "user", "parts": parts}]}
    if opts:
        body["generationConfig"] = dict(opts)

    started = time.time()
    problems = []
    for name in candidates[:3]:
        try:
            data = _gemini_call(f"models/{name}:generateContent", body, timeout=HTTP_TIMEOUT)
        except EngineError as exc:
            problems.append(f"{name}: {exc}")
            continue
        blob = _gemini_extract_image(data)
        if not blob:
            problems.append(f"{name}: replied without an image")
            continue
        path = out_path or _out_path("gemini")
        tmp = path + ".part"
        with open(tmp, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, path)
        _validate_image(path, f"Gemini {name}")
        return {"path": path, "engine": "gemini", "model": name,
                "seconds": round(time.time() - started, 1)}
    raise EngineError(" | ".join(problems) or "Gemini returned no image")


def _gemini_extract_image(data):
    """Pull the first inline image out of a generateContent response."""
    for cand in data.get("candidates") or []:
        for part in ((cand.get("content") or {}).get("parts") or []):
            blob = part.get("inline_data") or part.get("inlineData")
            if not blob:
                continue
            raw = blob.get("data")
            if not raw:
                continue
            try:
                decoded = base64.b64decode(raw)
            except Exception:
                continue
            if len(decoded) >= MIN_IMAGE_BYTES:
                return decoded
    return None


# --- dispatch --------------------------------------------------------------

def available():
    """What this box can actually do right now, with the reason when it cannot."""
    return {
        "hf_space": {"ready": True, "cost": "free",
                     "note": ("token set, full quota" if hf_has_token()
                              else "anonymous: fast models only, edits will "
                                   "hit the free GPU quota")},
        "fal": {"ready": fal_available(), "cost": "~Rs 3-13/image",
                "note": "ready" if fal_available() else "no FAL_KEY set"},
        "vertex": {"ready": vertex_available(),
                   "cost": "your Cloud credits, then ~Rs 6/image",
                   "note": _vertex_note()},
        "gemini": {"ready": gemini_available(), "cost": "free tier, then paid",
                   "note": ("ready" if gemini_available()
                            else "no GEMINI_API_KEY set (free from AI Studio)")},
        "codex": {"ready": codex_available(), "cost": "ChatGPT subscription",
                  "note": _codex_note()},
    }


def _vertex_note():
    st = vertex_status()
    if not st.get("connected"):
        return "no service account installed"
    return f"project {st.get('project')} in {st.get('region')}"


def _codex_note():
    if not os.path.exists(CODEX_BIN):
        return "Codex CLI not installed"
    probe = _codex_probe()
    if probe is None:
        return "untested"
    if probe.get("ok"):
        return f"working, last checked {probe.get('checked')}"
    return f"{probe.get('note') or 'no image tool'} ({probe.get('checked')})"


def generate(prompt, images=None, engine="auto", model=None, opts=None,
             out_path=None):
    """Run one generation, falling back through whatever is available."""
    images = [p for p in (images or []) if p and os.path.exists(p)]
    if engine and engine != "auto":
        order = [engine]
    else:
        # Gemini first when it is configured: it is the one that actually has
        # a working free tier, and it is what Schezan already uses by hand.
        order = ["vertex"] if vertex_available() else []
        if gemini_available():
            order.append("gemini")
        if fal_available():
            order.append("fal")
        order.append("hf_space")
        if codex_available():
            order.append("codex")
    problems = []
    for name in order:
        try:
            if name == "vertex":
                return generate_vertex(prompt, images, model, opts, out_path)
            if name == "gemini":
                return generate_gemini(prompt, images, model, opts, out_path)
            if name == "fal":
                return generate_fal(prompt, images, model or "edit-cheap",
                                    opts, out_path)
            if name == "hf_space":
                space = model or ("flux-kontext" if images else "flux-schnell")
                return generate_hf(prompt, images, space, opts, out_path)
            if name == "codex":
                return generate_codex(prompt, images, opts, out_path)
            problems.append(f"{name}: unknown engine")
        except EngineError as exc:
            problems.append(str(exc))
    raise EngineError(" | ".join(problems) or "no engine available")




# --- Google Vertex AI (service account) ------------------------------------
#
# The same Gemini image models, reached through Google Cloud. Two reasons this
# is the right door rather than an API key:
#
#   Billing runs through GCP, so the Google Developer Program Cloud credits
#   that come with an AI Pro subscription are applied before anything is
#   charged. At current prices that covers well over a hundred renders a month.
#
#   A service account holding only roles/aiplatform.user on one project can
#   reach Vertex AI and nothing else. User OAuth would have needed the
#   cloud-platform scope, which grants this app every resource in every
#   project on that account — far too much for a render tool, and on the same
#   OAuth client that already holds Drive, Gmail and Calendar.
#
# The key's own JSON carries project_id, so nothing has to be discovered and
# the account needs no permission beyond Vertex itself.

VERTEX_SA_FILE = "/root/ops-dashboard/.vertex-service-account.json"
VERTEX_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
VERTEX_REGION_FILE = "/root/ops-dashboard/data/.vertex-region.json"
# `global` first, and it is not a preference: as of Sept 2026 it is the ONLY
# location that serves the Gemini image models. Every regional endpoint answers
# 404 with "not found or your project does not have access", which reads like a
# permissions problem and is really a routing one. The others stay listed
# because text models do serve regionally and that may change.
VERTEX_REGIONS = ("global", "us-central1", "asia-south1", "europe-west4")
VERTEX_PREFER = ("gemini-3.1-flash-image", "gemini-3-pro-image",
                 "gemini-3.1-flash-lite-image")
VERTEX_COST = {"gemini-3.1-flash-image": 0.067,
               "gemini-3-pro-image": 0.134,
               "gemini-3.1-flash-lite-image": 0.034}

_vertex_token_cache = {"token": None, "expires": 0.0}


def _vertex_sa():
    """The service-account JSON, or None. Never raises."""
    try:
        with open(VERTEX_SA_FILE) as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if not (data.get("client_email") and data.get("private_key")
            and data.get("project_id")):
        return None
    return data


def vertex_available():
    return _vertex_sa() is not None


def _vertex_access_token(force=False):
    """Mint a short-lived access token from the service account key.

    Standard JWT-bearer flow: sign a claim set with the account's private key
    and exchange it. Tokens last an hour; this caches until a minute before
    expiry so a long batch does not re-mint on every image.
    """
    now = time.time()
    if not force and _vertex_token_cache["token"] and _vertex_token_cache["expires"] > now + 60:
        return _vertex_token_cache["token"]

    sa = _vertex_sa()
    if not sa:
        raise EngineError("no Vertex service account installed")
    try:
        import jwt as pyjwt
    except ImportError:
        raise EngineError("PyJWT is not installed on this box")

    token_uri = sa.get("token_uri") or "https://oauth2.googleapis.com/token"
    claims = {"iss": sa["client_email"], "scope": VERTEX_SCOPE,
              "aud": token_uri, "iat": int(now), "exp": int(now) + 3600}
    try:
        assertion = pyjwt.encode(claims, sa["private_key"], algorithm="RS256")
    except Exception as exc:
        raise EngineError(f"could not sign with that service-account key: {exc}")

    body = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": assertion}).encode()
    req = urllib.request.Request(
        token_uri, data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:220]
        raise EngineError(f"Google rejected the service account ({exc.code}): {detail}")
    except OSError as exc:
        raise EngineError(f"could not reach Google to sign in: {exc}")

    token = data.get("access_token")
    if not token:
        raise EngineError("Google returned no access token")
    _vertex_token_cache["token"] = token
    _vertex_token_cache["expires"] = now + float(data.get("expires_in") or 3600)
    return token


def vertex_region():
    try:
        with open(VERTEX_REGION_FILE) as fh:
            r = json.load(fh).get("region")
        if r:
            return r
    except (OSError, json.JSONDecodeError):
        pass
    return VERTEX_REGIONS[0]


def vertex_set_region(region):
    region = str(region or "").strip()[:40]
    if region not in VERTEX_REGIONS:
        raise EngineError(f"region must be one of {', '.join(VERTEX_REGIONS)}")
    try:
        os.makedirs(os.path.dirname(VERTEX_REGION_FILE), exist_ok=True)
        with open(VERTEX_REGION_FILE, "w") as fh:
            json.dump({"region": region}, fh)
    except OSError as exc:
        raise EngineError(f"could not save the region: {exc}")
    return region


def vertex_status():
    """What the Engines pane shows. Never raises, never reveals the key."""
    sa = _vertex_sa()
    if not sa:
        return {"connected": False}
    return {"connected": True, "project": sa.get("project_id"),
            "account": sa.get("client_email"), "region": vertex_region(),
            "regions": list(VERTEX_REGIONS)}


def vertex_install(raw, verify=True):
    """Store a service-account key after checking it actually works."""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise EngineError("that is not valid JSON")
    else:
        data = raw
    if not isinstance(data, dict):
        raise EngineError("that is not a service-account key file")
    if data.get("type") != "service_account":
        raise EngineError("that JSON is not a service-account key "
                          "(expected \"type\": \"service_account\")")
    for field in ("client_email", "private_key", "project_id"):
        if not data.get(field):
            raise EngineError(f"that key file is missing {field}")

    previous = None
    if os.path.exists(VERTEX_SA_FILE):
        try:
            with open(VERTEX_SA_FILE) as fh:
                previous = fh.read()
        except OSError:
            previous = None

    folder = os.path.dirname(VERTEX_SA_FILE)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".vertex-sa.")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, VERTEX_SA_FILE)
    except Exception as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise EngineError(f"could not store the key: {exc}")

    _vertex_token_cache["token"] = None
    _vertex_token_cache["expires"] = 0.0
    if not verify:
        return {"project": data["project_id"], "account": data["client_email"],
                "note": "stored, not verified"}
    try:
        _vertex_access_token(force=True)
    except EngineError:
        # Put back whatever was working before rather than leaving a dud.
        if previous is not None:
            try:
                with open(VERTEX_SA_FILE, "w") as fh:
                    fh.write(previous)
                os.chmod(VERTEX_SA_FILE, 0o600)
            except OSError:
                pass
        else:
            try:
                os.unlink(VERTEX_SA_FILE)
            except OSError:
                pass
        raise
    return {"project": data["project_id"], "account": data["client_email"],
            "note": "signed in"}


def vertex_forget():
    try:
        os.unlink(VERTEX_SA_FILE)
    except OSError:
        pass
    _vertex_token_cache["token"] = None
    _vertex_token_cache["expires"] = 0.0


def generate_vertex(prompt, images=None, model=None, opts=None, out_path=None):
    """Generate or edit an image through Vertex AI on the owner's project."""
    sa = _vertex_sa()
    if not sa:
        raise EngineError("no Vertex service account installed")
    token = _vertex_access_token()
    project, region = sa["project_id"], vertex_region()

    parts = [{"text": prompt}]
    for path in (images or [])[:6]:
        mime = mimetypes.guess_type(path)[0] or "image/png"
        with open(path, "rb") as fh:
            raw = fh.read()
        if len(raw) > MAX_INPUT_BYTES:
            raise EngineError(f"{os.path.basename(path)} is over 8 MB")
        parts.append({"inlineData": {"mimeType": mime,
                                     "data": base64.b64encode(raw).decode()}})

    body = {"contents": [{"role": "user", "parts": parts}],
            "generationConfig": dict(opts or {})}
    # An image model must be told an image is wanted back, or it answers in prose.
    body["generationConfig"].setdefault("responseModalities", ["TEXT", "IMAGE"])

    started = time.time()
    problems = []
    # If a regional endpoint 404s, fall back to global once rather than
    # reporting "no access" for what is really the wrong location.
    regions = [region] if region == "global" else [region, "global"]
    for name in ([model] if model else list(VERTEX_PREFER)):
      for region in regions:
        host = ("aiplatform.googleapis.com" if region == "global"
                else f"{region}-aiplatform.googleapis.com")
        # v1beta1, not v1: the Gemini image models are only published on the
        # beta surface, and v1 answers 404 in a way that reads like "no access"
        # rather than "wrong API version".
        url = (f"https://{host}/v1beta1/projects/{project}/locations/{region}"
               f"/publishers/google/models/{name}:generateContent")
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            problems.append(f"{name} in {region}: {exc.code} {detail}")
            continue
        except OSError as exc:
            raise EngineError(f"could not reach Vertex AI: {exc}")

        blob = _gemini_extract_image(data)
        if not blob:
            problems.append(f"{name} in {region}: replied without an image")
            continue
        path = out_path or _out_path("vertex")
        tmp = path + ".part"
        with open(tmp, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, path)
        _validate_image(path, f"Vertex {name}")
        if region != vertex_region():
            vertex_set_region(region)   # remember what actually worked
        return {"path": path, "engine": "vertex", "model": name,
                "region": region, "cost_usd": VERTEX_COST.get(name),
                "seconds": round(time.time() - started, 1)}
    raise EngineError(" | ".join(problems) or "Vertex AI returned no image")


if __name__ == "__main__":
    print(json.dumps(available(), indent=1))
