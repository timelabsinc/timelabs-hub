"""The photo reader either gets the picture to the model or says nobody
looked. It must never return an answer for a photo that was not attached."""
import json
import os
import shutil
import stat
import tempfile
import unittest

import photo_reader

# A stand-in for the Codex CLI: records what it was given and answers through
# the -o file, the way the real one does.
STUB = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
images = [args[i + 1] for i, a in enumerate(args) if a == "-i"]
out = args[args.index("-o") + 1]
mode = os.environ.get("STUB_MODE", "ok")
if mode == "fail":
    sys.exit(3)
if mode == "silent":
    sys.exit(0)
json.dump({"images": images, "all_exist": all(os.path.isfile(p) for p in images),
           "prompt": sys.stdin.read(), "args": args}, open(out, "w"))
'''


class PhotoReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.stub = os.path.join(self.tmp, "codex")
        with open(self.stub, "w") as f:
            f.write(STUB)
        os.chmod(self.stub, os.stat(self.stub).st_mode | stat.S_IEXEC)
        self.photo = os.path.join(self.tmp, "watch.jpg")
        with open(self.photo, "wb") as f:
            f.write(b"\xff\xd8\xff\xe0" + b"0" * 32)
        self._bin = photo_reader.CODEX_BIN
        photo_reader.CODEX_BIN = self.stub
        os.environ.pop("STUB_MODE", None)

    def tearDown(self):
        photo_reader.CODEX_BIN = self._bin
        os.environ.pop("STUB_MODE", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_photo_is_attached_and_the_prompt_goes_in_on_stdin(self):
        seen = json.loads(photo_reader.ask([self.photo, self.photo], "what is this?"))
        self.assertEqual(len(seen["images"]), 2)
        self.assertTrue(seen["all_exist"])
        self.assertEqual(seen["prompt"], "what is this?")
        self.assertNotIn("what is this?", seen["args"])

    def test_the_run_is_boxed_in(self):
        seen = json.loads(photo_reader.ask([self.photo], "x"))
        for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules"):
            self.assertIn(flag, seen["args"])
        self.assertEqual(seen["args"][seen["args"].index("--sandbox") + 1], "read-only")
        work = seen["args"][seen["args"].index("-C") + 1]
        self.assertTrue(all(p.startswith(work + os.sep) for p in seen["images"]))
        self.assertNotIn(self.photo, seen["images"])        # a copy, never the original
        self.assertFalse(os.path.exists(work))              # and nothing is kept

    def test_no_answer_is_none_never_a_guess(self):
        for mode in ("fail", "silent"):
            os.environ["STUB_MODE"] = mode
            self.assertIsNone(photo_reader.ask([self.photo], "x"))

    def test_nothing_to_look_at_is_none(self):
        self.assertIsNone(photo_reader.ask([], "x"))
        self.assertIsNone(photo_reader.ask([os.path.join(self.tmp, "gone.jpg")], "x"))
        photo_reader.CODEX_BIN = os.path.join(self.tmp, "not-installed")
        self.assertIsNone(photo_reader.ask([self.photo], "x"))

    def test_at_most_four_photos_are_sent(self):
        seen = json.loads(photo_reader.ask([self.photo] * 9, "x"))
        self.assertEqual(len(seen["images"]), photo_reader.MAX_PHOTOS)


if __name__ == "__main__":
    unittest.main()
