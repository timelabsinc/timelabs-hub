#!/usr/bin/env python3
"""Bring-your-own-key storage for Labs Renders.

Keys live in /root/ops-dashboard/.env at 0600, which is where the rest of this
app already reads its secrets from. Three rules, none of them negotiable:

  1. A key is never returned to the browser. The UI is told only whether one
     is set, its last four characters, and when it was saved.
  2. A key is validated against its provider before it is written, so a typo
     fails at paste time rather than inside a render an hour later.
  3. Writing is admin-only and the file is rewritten atomically, preserving
     every other line, because this .env holds the Shopify and Google
     credentials too and a clumsy write would take the whole app down.
"""
import json
import os
import re
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ENV_FILE = "/root/ops-dashboard/.env"
META_FILE = "/root/ops-dashboard/data/.engine-keys.json"

# What the UI may offer. `probe` returns (ok, message) and must never raise.
PROVIDERS = {
    "gemini": {
        "env": "GEMINI_API_KEY",
        "label": "Google Gemini",
        "hint": "Free to create at aistudio.google.com/apikey",
        "pattern": r"^AIza[0-9A-Za-z_\-]{30,}$",
    },
    "fal": {
        "env": "FAL_KEY",
        "label": "fal.ai",
        "hint": "From fal.ai/dashboard/keys",
        "pattern": r"^[0-9a-f\-]{8,}:[0-9a-f]{16,}$",
    },
    "huggingface": {
        "env": "HF_TOKEN",
        "label": "Hugging Face",
        "hint": "Read token from huggingface.co/settings/tokens",
        "pattern": r"^hf_[0-9A-Za-z]{20,}$",
    },
    "openai": {
        "env": "OPENAI_API_KEY",
        "label": "OpenAI",
        "hint": "From platform.openai.com/api-keys",
        "pattern": r"^sk-[0-9A-Za-z_\-]{20,}$",
    },
}


def _read_env():
    """Every line of .env, in order, so a rewrite loses nothing."""
    try:
        with open(ENV_FILE) as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def _env_value(name):
    for line in _read_env():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        if key.strip() == name:
            return raw.strip().strip('"').strip("'")
    return ""


def _meta():
    try:
        with open(META_FILE) as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}


def _remember(provider, actor):
    data = _meta()
    data[provider] = {"saved_at": time.strftime("%Y-%m-%d %H:%M"),
                      "saved_by": actor or "unknown"}
    try:
        os.makedirs(os.path.dirname(META_FILE), exist_ok=True)
        with open(META_FILE, "w") as fh:
            json.dump(data, fh)
    except OSError:
        pass


def status():
    """What the UI may know: set or not, last four, when. Never the key."""
    meta = _meta()
    out = {}
    for name, spec in PROVIDERS.items():
        value = _env_value(spec["env"])
        info = meta.get(name) or {}
        out[name] = {
            "label": spec["label"],
            "env": spec["env"],
            "hint": spec["hint"],
            "set": bool(value),
            "tail": ("…" + value[-4:]) if len(value) > 8 else "",
            "saved_at": info.get("saved_at"),
        }
    return out


def _write_env(name, value):
    """Replace or append one key, preserving the rest of the file exactly."""
    lines = _read_env()
    line = f"{name}={value}"
    replaced = False
    for i, existing in enumerate(lines):
        stripped = existing.strip()
        if stripped.startswith(f"{name}=") or stripped.startswith(f"#{name}="):
            lines[i] = line
            replaced = True
            break
    if not replaced:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(line)

    folder = os.path.dirname(ENV_FILE)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".env.")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write("\n".join(lines).rstrip("\n") + "\n")
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)   # 0600, same as before
        os.replace(tmp, ENV_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def probe(provider, key):
    """Ask the provider whether this key works. Returns (ok, message)."""
    try:
        if provider == "gemini":
            url = ("https://generativelanguage.googleapis.com/v1beta/models?key="
                   + urllib.parse.quote(key))
            with urllib.request.urlopen(url, timeout=25) as resp:
                data = json.loads(resp.read().decode())
            models = [(m.get("name") or "").split("/")[-1]
                      for m in (data.get("models") or [])]
            image = [m for m in models if "image" in m.lower()]
            if not image:
                return False, ("the key works but this account has no "
                               "image-capable model")
            return True, f"{len(models)} models, {len(image)} of them image: " + \
                         ", ".join(sorted(image)[:4])

        if provider == "huggingface":
            req = urllib.request.Request(
                "https://huggingface.co/api/whoami-v2",
                headers={"Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                who = json.loads(resp.read().decode())
            return True, "signed in as " + str(who.get("name") or "unknown")

        if provider == "fal":
            # fal has no cheap whoami; a malformed key is the common mistake
            # and the pattern check above already caught it.
            return True, "saved (not verified: fal has no free check endpoint)"

        if provider == "openai":
            req = urllib.request.Request(
                "https://api.openai.com/v1/models",
                headers={"Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode())
            return True, f"{len(data.get('data') or [])} models available"
    except urllib.error.HTTPError as exc:
        return False, f"the provider rejected it ({exc.code})"
    except OSError as exc:
        return False, f"could not reach the provider: {exc}"
    except (json.JSONDecodeError, ValueError):
        return False, "the provider replied with something unreadable"
    return False, "unknown provider"


def save(provider, key, actor=None, verify=True):
    """Validate then store a key. Raises ValueError with a readable reason."""
    spec = PROVIDERS.get(provider)
    if not spec:
        raise ValueError(f"unknown provider {provider!r}")
    key = (key or "").strip()
    if not key:
        raise ValueError("paste a key first")
    if len(key) > 500:
        raise ValueError("that does not look like a key")
    if not re.match(spec["pattern"], key):
        raise ValueError(f"that does not look like a {spec['label']} key")

    note = "saved"
    if verify:
        ok, note = probe(provider, key)
        if not ok:
            raise ValueError(note)

    _write_env(spec["env"], key)
    _remember(provider, actor)
    # Make it live for this process too, so the next render sees it without
    # waiting for a service restart.
    os.environ[spec["env"]] = key
    return note


def forget(provider, actor=None):
    spec = PROVIDERS.get(provider)
    if not spec:
        raise ValueError(f"unknown provider {provider!r}")
    _write_env(spec["env"], "")
    os.environ.pop(spec["env"], None)
    _remember(provider, actor)


if __name__ == "__main__":
    print(json.dumps(status(), indent=1))
