#!/usr/bin/env python3
"""Ask a vision model about photos, with the photos actually attached.

Why this exists: on 2026-11-22 two features that "read a photo" turned out
not to be looking at it. They handed a model a file path and asked it to use
its vision tool. When that tool was missing (Hermes one-shot mode on the
fallback model) or the Claude route was refused, the model still answered:
a silver strap for a watch on black rubber, "ROLEX, white dial" for a Seiko
mod, and by Hermes's own history whole product listings for parts nobody saw.
Nothing in the reply said it was blind.

The fix is structural rather than a better prompt: the image goes in as an
attachment (`codex exec -i`), so the model either receives the pixels or the
call fails. There is no path where it answers from a filename.

Isolation, the same as Command's /vision: only copies of the photos in a
throwaway directory, read-only sandbox, no user config, no rules, nothing
kept afterwards. The reply is returned as text for the caller to parse and
is never acted on.

Stdlib only; agent_chat_server (system Python) imports this.
"""
import os
import shutil
import subprocess
import tempfile
import threading

CODEX_BIN = "/usr/local/bin/codex"
MAX_PHOTOS = 4
# Each read starts a process; two at a time keeps a burst from piling up.
SLOTS = threading.BoundedSemaphore(2)


def available():
    return os.path.isfile(CODEX_BIN)


def ask(paths, prompt, timeout=90, effort="low"):
    """The model's answer about these photos, or None if they could not be
    read. None always means "nobody looked": callers must treat it as a
    failure and never fall back to a model that only has the file name."""
    photos = [p for p in (paths or []) if p and os.path.isfile(p)][:MAX_PHOTOS]
    if not photos or not available():
        return None
    if not SLOTS.acquire(timeout=timeout):
        return None
    work = tempfile.mkdtemp(prefix="labs-photo-")
    try:
        answer_path = os.path.join(work, "answer.txt")
        cmd = [CODEX_BIN, "exec", "--skip-git-repo-check", "--ephemeral",
               "--ignore-user-config", "--ignore-rules", "-C", work,
               "--sandbox", "read-only", "-c", f"model_reasoning_effort={effort}",
               "-o", answer_path]
        for i, path in enumerate(photos):
            ext = os.path.splitext(path)[1].lower()
            copy = os.path.join(work, f"photo{i + 1}{ext if ext in ('.jpg', '.jpeg', '.png', '.webp') else '.jpg'}")
            shutil.copyfile(path, copy)
            cmd += ["-i", copy]
        # The prompt goes in on stdin: -i takes several values, so a prompt
        # placed after it would be read as one more image path.
        done = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                              timeout=timeout)
        answer = ""
        if os.path.isfile(answer_path):
            with open(answer_path) as f:
                answer = f.read().strip()
        if done.returncode != 0 or not answer:
            print(f"[photo-reader] no answer: {done.stderr[-300:]}", flush=True)
            return None
        return answer
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"[photo-reader] failed: {e}", flush=True)
        return None
    finally:
        SLOTS.release()
        shutil.rmtree(work, ignore_errors=True)
