"""Colourways: the listing words, the tags, the admin gate and the picture
paste-back. Nothing here writes to the store or calls an image engine."""
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, "/root/ops-dashboard")

import colourways_http  # noqa: E402
import colourways_lib as L  # noqa: E402

IMAGING_PY = "/root/ops-dashboard/venv-imaging/bin/python"


class WordSwapTests(unittest.TestCase):
    def test_keeps_capitals_and_leaves_markup_alone(self):
        out = L.swap_words('A <b class="blue">blue dial</b>, Blue, BLUE.',
                           [["Blue", "Purple"]], is_html=True)
        self.assertEqual(out, 'A <b class="blue">purple dial</b>, Purple, PURPLE.')

    def test_fixes_the_article(self):
        self.assertEqual(L.swap_words("A blue dial", [["blue", "olive green"]]),
                         "An olive green dial")
        self.assertEqual(L.swap_words("An orange dial", [["orange", "red"]]),
                         "A red dial")

    def test_pairs_do_not_chain(self):
        # blue->green must not then be turned red by the second pair
        self.assertEqual(L.swap_words("blue and green", [["blue", "green"], ["green", "red"]]),
                         "green and red")

    def test_whole_words_only(self):
        self.assertEqual(L.swap_words("bluebird ice-blue blue", [["blue", "red"]]),
                         "bluebird ice-blue red")

    def test_handle(self):
        self.assertEqual(L.swap_handle("seikojust-geometric-blue-dial", [["Blue", "Ice Blue"]]),
                         "seikojust-geometric-ice-blue-dial")

    def test_marks_for_preview(self):
        self.assertIn("<mark>Purple</mark>",
                      L.swap_words("<p>Blue</p>", [["Blue", "Purple"]], is_html=True, mark=True))

    def test_preview_strips_active_content(self):
        out = L.preview_html('<p onclick="x()">a<script>alert(1)</script>'
                             '<a href="javascript:y()">b</a></p>')
        self.assertNotIn("script", out)
        self.assertNotIn("onclick", out)
        self.assertNotIn("javascript:", out)

    def test_bad_pairs_are_dropped(self):
        self.assertEqual(L._clean_pairs([["", "x"], ["Blue", "Blue"], ["Blue", "<b>"],
                                         ["Blue", "Purple"], "junk"]),
                         [["Blue", "Purple"]])


class ColourTests(unittest.TestCase):
    def test_tags(self):
        self.assertEqual(L.colour_tag("Ice Blue"), "colour-ice-blue")
        self.assertEqual(L.colour_tag("Purple"), "colour-pink")
        self.assertEqual(L.colour_tag("Olive Green"), "colour-green")
        self.assertIsNone(L.colour_tag("Mystery"))

    def test_earned_tags_are_not_copied(self):
        tags, dropped, added = L.plan_tags(
            ["badge-trending", "colour-blue", "line-seijust", "ready-to-ship",
             "new-launch", "strap-steel"], "Purple")
        self.assertEqual(tags, ["line-seijust", "strap-steel", "colour-pink"])
        self.assertEqual(set(dropped), {"badge-trending", "colour-blue",
                                        "ready-to-ship", "new-launch"})
        self.assertEqual(added, ["colour-pink"])

    def test_measured_colour_check(self):
        self.assertTrue(L.colour_matches("Black", "Grey"))
        self.assertTrue(L.colour_matches("Ice Blue", "Turquoise"))
        self.assertFalse(L.colour_matches("Black", "Brown"))
        self.assertFalse(L.colour_matches("Green", "Purple"))
        self.assertTrue(L.colour_matches("Mystery", "Purple"))   # unknown: do not block

    def test_colour_words(self):
        self.assertEqual(L.colour_words_in("Geometric Ice Blue Dial, blue hands"),
                         ["ice blue", "blue"])


class _FakeHandler:
    """Just enough of the server's request handler for colourways_http."""

    def __init__(self, body):
        raw = json.dumps(body).encode()
        self.headers = {"Content-Length": str(len(raw))}
        self.rfile = io.BytesIO(raw)
        self.sent = None

    def _json(self, status, payload):
        self.sent = (status, payload)


class PublishGateTests(unittest.TestCase):
    def test_only_an_admin_can_publish(self):
        h = _FakeHandler({"id": 1, "status": "ACTIVE"})
        colourways_http._RECOVERED = True      # do not touch real rows
        colourways_http.post(h, "/colourways/publish", actor="someone", admin=False)
        self.assertEqual(h.sent[0], 403)

    def test_unknown_files_are_not_served(self):
        h = _FakeHandler({})
        colourways_http._RECOVERED = True
        colourways_http.get(h, "/colourways/file/1/../../.env", "", admin=True)
        self.assertEqual(h.sent[0], 404)
        h = _FakeHandler({})
        colourways_http.get(h, "/colourways/file/1/answer-base.png", "", admin=True)
        self.assertEqual(h.sent[0], 404)


@unittest.skipUnless(os.path.exists(IMAGING_PY), "venv-imaging is not installed")
class PictureTests(unittest.TestCase):
    """Synthetic photos: a grey watch head with a navy dial on a pale backdrop."""

    SCRIPT = textwrap.dedent('''
        import json, sys
        import numpy as np
        from PIL import Image, ImageDraw
        sys.path.insert(0, "/root/ops-dashboard")
        import colourways_img as C
        out = {}
        # a base photo: case ring, navy dial, white index, backdrop #f8f9f4
        base = Image.new("RGB", (900, 975), (248, 249, 244))
        d = ImageDraw.Draw(base)
        d.rectangle([380, 0, 520, 975], fill=(170, 170, 172))          # bracelet
        d.ellipse([200, 230, 700, 730], fill=(150, 150, 155))          # case
        d.ellipse([280, 310, 620, 650], fill=(20, 30, 90))             # dial
        d.rectangle([444, 330, 456, 380], fill=(240, 240, 240))       # an index
        d.rectangle([400, 560, 500, 572], fill=(240, 240, 240))       # a printed word
        base.save(sys.argv[1] + "/base.jpg", quality=95)
        prep = C.head_frame(C._open(sys.argv[1] + "/base.jpg"))
        out["frame"] = prep
        frame = prep or C.full_frame(base)
        # the "engine": the dial repainted purple, the word misspelt (a gap in
        # it), a mark it invented, and the whole picture nudged a little
        ans = Image.open(sys.argv[1] + "/base.jpg").convert("RGB")
        da = ImageDraw.Draw(ans)
        da.ellipse([280, 310, 620, 650], fill=(120, 40, 200))
        da.rectangle([444, 330, 456, 380], fill=(240, 240, 240))
        da.rectangle([400, 560, 446, 572], fill=(240, 240, 240))
        da.rectangle([450, 560, 500, 572], fill=(240, 240, 240))
        da.rectangle([520, 470, 532, 482], fill=(240, 240, 240))
        ans = C.frame_pixels(ans, frame).resize((1024, 1024))
        ans = ans.transform(ans.size, Image.AFFINE, (1, 0, -3, 0, 1, 2), fillcolor=(248, 249, 244))
        ans.save(sys.argv[1] + "/answer.png")
        rep = C.finish(C._open(sys.argv[1] + "/base.jpg"), frame,
                       C._open(sys.argv[1] + "/answer.png"), "dial", sys.argv[1] + "/out.jpg")
        out["report"] = rep
        res = np.asarray(Image.open(sys.argv[1] + "/out.jpg").convert("RGB")).astype(int)
        org = np.asarray(Image.open(sys.argv[1] + "/base.jpg").convert("RGB")).astype(int)
        out["dial_px"] = res[480, 330].tolist()
        out["index_px"] = res[355, 450].tolist()
        out["gap_px"] = res[566, 448].tolist()
        out["word_px"] = res[566, 420].tolist()
        out["invented_px"] = res[476, 526].tolist()
        out["outside_max_diff"] = int(abs(res[:200] - org[:200]).max())
        out["case_max_diff"] = int(abs(res[480, 215:265] - org[480, 215:265]).max())
        # a white dial: the parts step stays off there until it is tested
        light = Image.new("RGB", (900, 975), (248, 249, 244))
        dl = ImageDraw.Draw(light)
        dl.rectangle([380, 0, 520, 975], fill=(170, 170, 172))
        dl.ellipse([200, 230, 700, 730], fill=(150, 150, 155))
        dl.ellipse([280, 310, 620, 650], fill=(236, 236, 232))
        dl.rectangle([444, 330, 456, 380], fill=(30, 30, 30))
        light.save(sys.argv[1] + "/light.jpg", quality=95)
        lans = light.copy()
        dla = ImageDraw.Draw(lans)
        dla.ellipse([280, 310, 620, 650], fill=(30, 60, 160))
        dla.rectangle([444, 330, 456, 380], fill=(230, 230, 230))
        lframe = C.head_frame(C._open(sys.argv[1] + "/light.jpg")) or C.full_frame(light)
        C.frame_pixels(lans, lframe).resize((1024, 1024)).save(sys.argv[1] + "/lanswer.png")
        out["light"] = C.finish(C._open(sys.argv[1] + "/light.jpg"), lframe,
                                C._open(sys.argv[1] + "/lanswer.png"), "dial", sys.argv[1] + "/lout.jpg")
        lres = np.asarray(Image.open(sys.argv[1] + "/lout.jpg").convert("RGB")).astype(int)
        out["light_dial_px"] = lres[480, 330].tolist()
        # a dial sheet: three dials on a carpet-grey table
        sheet = Image.new("RGB", (1200, 800), (163, 162, 152))
        sd = ImageDraw.Draw(sheet)
        for (x, y, c) in ((250, 300, (110, 60, 230)), (600, 420, (150, 30, 40)), (950, 330, (25, 25, 30))):
            sd.ellipse([x - 160, y - 160, x + 160, y + 160], fill=c)
        sheet.save(sys.argv[1] + "/sheet.jpg", quality=92)
        found = C.find_dials(C._open(sys.argv[1] + "/sheet.jpg"))
        out["dials"] = [[round(c["x"]), round(c["y"]), round(c["r"])] for c in found]
        out["names"] = [C.colour_name(C._disc_pixels(np.asarray(C._open(sys.argv[1] + "/sheet.jpg")).astype("float32"),
                                                     c["x"], c["y"], c["r"])) for c in found]
        print(json.dumps(out))
    ''')

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        script = os.path.join(cls.tmp.name, "probe.py")
        with open(script, "w") as fh:
            fh.write(cls.SCRIPT)
        proc = subprocess.run([IMAGING_PY, script, cls.tmp.name],
                              capture_output=True, text=True, timeout=180)
        if proc.returncode != 0:
            raise AssertionError(proc.stderr[-2000:])
        cls.out = json.loads(proc.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_head_is_found(self):
        self.assertIsNotNone(self.out["frame"])

    def test_dial_changes_and_nothing_else_does(self):
        rep = self.out["report"]
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["shape"], "circle")
        # The fake engine moved the picture 3px right and 2px up in its own
        # 1024px square; undoing that in the frame's pixels is the inverse.
        n = self.out["frame"][2] - self.out["frame"][0]
        self.assertLessEqual(abs(rep["dx"] + 3 * n / 1024), 1)
        self.assertLessEqual(abs(rep["dy"] - 2 * n / 1024), 1)
        r, g, b = self.out["dial_px"]
        self.assertGreater(b, 150)
        self.assertGreater(r, 80)                               # purple now, not navy
        self.assertLessEqual(self.out["outside_max_diff"], 8)   # backdrop untouched
        self.assertLessEqual(self.out["case_max_diff"], 8)      # case untouched

    def test_index_survives(self):
        self.assertGreater(min(self.out["index_px"]), 200)

    def test_original_print_is_kept(self):
        # The misspelt word comes back whole, from the original photo, and the
        # mark the model invented gives way to the new dial colour.
        self.assertTrue(self.out["report"]["parts"]["used"], self.out["report"])
        self.assertGreater(min(self.out["word_px"]), 200)
        self.assertGreater(min(self.out["gap_px"]), 190)
        r, g, b = self.out["invented_px"]
        self.assertGreater(b, 150)
        self.assertLess(g, 100)

    def test_light_dial_keeps_the_models_print(self):
        rep = self.out["light"]
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["parts"], {"used": False, "why": "light dial"})
        r, g, b = self.out["light_dial_px"]
        self.assertGreater(b, 120)
        self.assertLess(r, 80)                                  # blue now, not white

    def test_sheet_dials(self):
        self.assertEqual(len(self.out["dials"]), 3)
        for (x, y, r), (ex, ey) in zip(self.out["dials"], ((250, 300), (600, 420), (950, 330))):
            self.assertLess(abs(x - ex), 8)
            self.assertLess(abs(y - ey), 8)
            self.assertLess(abs(r - 160), 10)
        self.assertEqual(self.out["names"], ["Purple", "Red", "Black"])


if __name__ == "__main__":
    unittest.main()
