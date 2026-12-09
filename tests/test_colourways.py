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


@unittest.skipUnless(os.path.exists(IMAGING_PY), "venv-imaging is not installed")
class CodeSwapTests(unittest.TestCase):
    """The dial swap done in code, on synthetic photos: a navy dial with steel
    hour bars, half-hour dots and hands, and a sheet with one loose purple
    dial on a table, photographed turned 20 degrees, with a date window.
    Also a black dial whose hour hand has a polished root by the cap as dark
    as the dial (the 5 Dec bug: that hand was lost)."""

    SCRIPT = textwrap.dedent(r"""
        import json, math, os, sys
        import numpy as np
        from PIL import Image, ImageDraw
        sys.path.insert(0, "/root/ops-dashboard")
        import colourways_swap as SW
        tmp = sys.argv[1]
        out = {}
        def watch(dial, steel, path):
            im = Image.new("RGB", (900, 975), (248, 249, 244))
            d = ImageDraw.Draw(im)
            d.rectangle([380, 0, 520, 975], fill=(170, 170, 172))     # bracelet
            d.ellipse([170, 200, 730, 760], fill=(150, 150, 155))     # case
            d.ellipse([200, 230, 700, 730], fill=dial)                # dial, r 250 at (450, 480)
            for k in range(12):
                a = k * np.pi / 6
                pts = []
                for (r, w) in ((170, 9), (230, 9), (230, -9), (170, -9)):
                    x = 450 + r * np.sin(a) + w * np.cos(a)
                    y = 480 - r * np.cos(a) + w * np.sin(a)
                    pts.append((x, y))
                d.polygon(pts, fill=steel)                            # hour bar
                a2 = a + np.pi / 12
                x, y = 450 + 200 * np.sin(a2), 480 - 200 * np.cos(a2)
                d.ellipse([x - 8, y - 8, x + 8, y + 8], fill=steel)   # half-hour dot
            d.line([(450, 480), (450, 330)], fill=steel, width=14)    # hour hand, to 12
            d.line([(450, 480), (590, 560)], fill=steel, width=10)    # minute hand
            d.ellipse([435, 465, 465, 495], fill=steel)
            im.save(path, quality=95)
        def turned(cx, cy, r, deg, u, v):
            a = math.radians(deg)
            return (cx + r * math.cos(a) + u * math.cos(a) - v * math.sin(a),
                    cy - r * math.sin(a) - u * math.sin(a) - v * math.cos(a))
        watch((22, 34, 92), (236, 236, 238), os.path.join(tmp, "navy.jpg"))
        watch((236, 236, 232), (206, 206, 206), os.path.join(tmp, "white.jpg"))
        # the loose dial, turned 20 degrees: minute dots, hour bars, a framed
        # date window at its 3 o'clock
        sheet = Image.new("RGB", (1000, 1000), (128, 126, 122))       # a grey table
        d = ImageDraw.Draw(sheet)
        d.ellipse([300, 300, 700, 700], fill=(118, 62, 196))
        for k in range(60):
            x, y = turned(500, 500, 185, 20 + 6 * k, 0, 0)
            d.ellipse([x - 2.5, y - 2.5, x + 2.5, y + 2.5], fill=(240, 240, 240))
        for k in range(12):
            d.polygon([turned(500, 500, 0, 20 + 30 * k, u, v)
                       for u, v in ((140, -4), (172, -4), (172, 4), (140, 4))], fill=(240, 240, 240))
        d.polygon([turned(500, 500, 125, 20, u, v) for u, v in ((-22, -16), (22, -16), (22, 16), (-22, 16))],
                  fill=(240, 240, 240))
        d.polygon([turned(500, 500, 125, 20, u, v) for u, v in ((-17, -11), (17, -11), (17, 11), (-17, 11))],
                  fill=(30, 30, 30))
        sheet.save(os.path.join(tmp, "sheet.jpg"), quality=95)
        dial = {"fx": 0.5, "fy": 0.5, "fr": 0.2}
        res = os.path.join(tmp, "out.jpg")
        out["navy"] = SW.swap(os.path.join(tmp, "navy.jpg"), os.path.join(tmp, "sheet.jpg"), dial, res)
        if out["navy"].get("ok"):
            a = np.asarray(Image.open(res).convert("RGB")).astype(int)
            o = np.asarray(Image.open(os.path.join(tmp, "navy.jpg")).convert("RGB")).astype(int)
            out["dial_px"] = a[409, 521].tolist()                      # plain dial at 1:30
            out["old_dot_px"] = a[287, 502].tolist()                   # the old half-hour dot
            out["hand_px"] = a[400, 450].tolist()                      # the hour hand
            out["window_px"] = a[472:489, 590:625].reshape(-1, 3).mean(0).round().tolist()
            out["unturned_px"] = a[426, 597].tolist()                  # the window, had it not turned
            out["backdrop_max_diff"] = int(np.abs(a[:150, :] - o[:150, :]).max())
        res2 = os.path.join(tmp, "out2.jpg")
        out["white"] = SW.swap(os.path.join(tmp, "white.jpg"), os.path.join(tmp, "sheet.jpg"), dial, res2)
        if out["white"].get("ok"):
            a = np.asarray(Image.open(res2).convert("RGB")).astype(int)
            out["white_dial_px"] = a[409, 521].tolist()
            out["white_hand_px"] = a[400, 450].tolist()
        # the dark root: black dial, hour hand to 2 dark for its first 26 px
        im = Image.new("RGB", (900, 975), (248, 249, 244))
        d = ImageDraw.Draw(im)
        d.rectangle([380, 0, 520, 975], fill=(170, 170, 172))
        d.ellipse([170, 200, 730, 760], fill=(150, 150, 155))
        d.ellipse([200, 230, 700, 730], fill=(24, 26, 30))
        for k in range(12):
            a = k * np.pi / 6
            d.polygon([(450 + r * np.sin(a) + w * np.cos(a), 480 - r * np.cos(a) + w * np.sin(a))
                       for (r, w) in ((175, 8), (230, 8), (230, -8), (175, -8))], fill=(235, 235, 237))
        def seg(r0, r1, deg, width, fill):
            t = math.radians(deg)
            d.line([(450 + r0 * math.sin(t), 480 - r0 * math.cos(t)),
                    (450 + r1 * math.sin(t), 480 - r1 * math.cos(t))], fill=fill, width=width)
        seg(14, 40, 60, 14, (30, 32, 36))
        seg(40, 150, 60, 14, (225, 225, 228))
        seg(0, 205, 300, 10, (232, 232, 234))
        d.ellipse([437, 467, 463, 493], fill=(210, 210, 212))
        im.save(os.path.join(tmp, "root.jpg"), quality=95)
        res4 = os.path.join(tmp, "out4.jpg")
        out["root"] = SW.swap(os.path.join(tmp, "root.jpg"), os.path.join(tmp, "sheet.jpg"), dial, res4)
        if out["root"].get("ok"):
            a = np.asarray(Image.open(res4).convert("RGB")).astype(int)
            t = math.radians(60)
            out["root_hand_px"] = a[int(round(480 - 100 * math.cos(t))), int(round(450 + 100 * math.sin(t)))].tolist()
            out["root_dial_px"] = a[409, 521].tolist()
        out["nowatch"] = SW.swap(os.path.join(tmp, "sheet.jpg"), os.path.join(tmp, "sheet.jpg"), dial,
                                 os.path.join(tmp, "out3.jpg"))
        out["nowatch_written"] = os.path.exists(os.path.join(tmp, "out3.jpg"))
        print(json.dumps(out))
    """)

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        script = os.path.join(cls.tmp.name, "probe.py")
        with open(script, "w") as fh:
            fh.write(cls.SCRIPT)
        proc = subprocess.run([IMAGING_PY, script, cls.tmp.name],
                              capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            raise AssertionError(proc.stderr[-2000:])
        cls.out = json.loads(proc.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _purple(self, px):
        r, g, b = px
        self.assertGreater(r, 80, px)
        self.assertGreater(b, 150, px)
        self.assertLess(g, 100, px)

    def test_the_loose_dial_replaces_the_watchs_own(self):
        rep = self.out["navy"]
        self.assertTrue(rep.get("ok"), rep)
        self._purple(self.out["dial_px"])
        self._purple(self.out["old_dot_px"])            # its old markers go with it

    def test_hands_and_everything_outside_stay(self):
        rep = self.out["navy"]
        self.assertEqual(rep["outside_changed_px"], 0)   # before the JPEG save
        self.assertGreaterEqual(rep["hands_kept_pct"], 95)
        self.assertGreater(min(self.out["hand_px"]), 200)
        self.assertLessEqual(self.out["backdrop_max_diff"], 6)   # JPEG save only

    def test_a_turned_loose_dial_is_set_upright_with_its_window_at_3(self):
        rep = self.out["navy"]
        self.assertAlmostEqual(rep["loose_dial"]["turn"], 20, delta=2)
        self.assertTrue(rep["loose_dial"]["window"])
        self.assertGreater(min(self.out["window_px"]), 170)       # a light date wheel at 3
        self._purple(self.out["unturned_px"])

    def test_a_light_dial_works_too(self):
        rep = self.out["white"]
        self.assertTrue(rep.get("ok"), rep)
        self._purple(self.out["white_dial_px"])
        for c in self.out["white_hand_px"]:
            self.assertLess(abs(c - 206), 12)             # the grey hand, kept

    def test_a_hand_with_a_dark_root_is_kept(self):
        rep = self.out["root"]
        self.assertTrue(rep.get("ok"), rep)
        self.assertGreater(min(self.out["root_hand_px"]), 200)    # still the light hand
        self._purple(self.out["root_dial_px"])

    def test_no_watch_no_picture(self):
        rep = self.out["nowatch"]
        self.assertFalse(rep["ok"])
        self.assertIn(rep["refused"], ("no_dial", "not_round", "no_hands"))
        self.assertTrue(rep["why"])
        self.assertFalse(self.out["nowatch_written"])


class CutoutSwapTests(unittest.TestCase):
    """A premium dial cutout (9 Dec): a PNG with a transparent backdrop,
    centre hole and date window, drawn off-centre in its canvas and squashed
    4% across, as the real cutouts are a little. Its minute-dot track must
    land at TRACK_AT of the watch's dial radius round the pivot, nothing of
    its backdrop (magenta here) may show, and a job whose dial.json names a
    sheet dial with a cutout-<n>.png beside it must take the cutout."""

    SCRIPT = textwrap.dedent(r"""
        import json, math, os, shutil, sys
        import numpy as np
        from PIL import Image, ImageDraw
        sys.path.insert(0, "/root/ops-dashboard")
        import colourways_swap as SW
        tmp = sys.argv[1]
        out = {}
        # the watch: a navy dial r 250 at (450, 480), steel bars and hands
        im = Image.new("RGB", (900, 975), (248, 249, 244))
        d = ImageDraw.Draw(im)
        d.rectangle([380, 0, 520, 975], fill=(170, 170, 172))
        d.ellipse([170, 200, 730, 760], fill=(150, 150, 155))
        d.ellipse([200, 230, 700, 730], fill=(22, 34, 92))
        for k in range(12):
            a = k * np.pi / 6
            d.polygon([(450 + r * np.sin(a) + w * np.cos(a), 480 - r * np.cos(a) + w * np.sin(a))
                       for (r, w) in ((170, 9), (230, 9), (230, -9), (170, -9))], fill=(236, 236, 238))
        d.line([(450, 480), (450, 330)], fill=(236, 236, 238), width=14)
        d.line([(450, 480), (590, 560)], fill=(236, 236, 238), width=10)
        d.ellipse([435, 465, 465, 495], fill=(236, 236, 238))
        im.save(os.path.join(tmp, "watch.jpg"), quality=95)
        # the cutout: emerald face, squashed 4% across, centred at (590, 610)
        # in a 1200 px canvas; backdrop, hole and window magenta and clear
        W_, cx, cy, sx = 1200, 590.0, 610.0, 0.96
        rgb = Image.new("RGB", (W_, W_), (255, 0, 255))
        alpha = Image.new("L", (W_, W_), 0)
        dr, da = ImageDraw.Draw(rgb), ImageDraw.Draw(alpha)
        def at(r, deg):                       # deg clockwise from 12
            t = math.radians(deg)
            return cx + sx * r * math.sin(t), cy - r * math.cos(t)
        def blob(r, deg, rad, fill):
            x, y = at(r, deg)
            dr.ellipse([x - sx * rad, y - rad, x + sx * rad, y + rad], fill=fill)
        dr.ellipse([cx - sx * 560, cy - 560, cx + sx * 560, cy + 560], fill=(20, 110, 50))
        da.ellipse([cx - sx * 560, cy - 560, cx + sx * 560, cy + 560], fill=255)
        for k in range(60):
            if k % 5:
                blob(470, 6 * k, 5, (245, 245, 245))          # minute dots
        for k in range(12):
            if k != 3:
                dr.polygon([at(r, 30 * k + w) for r, w in ((300, -2.5), (420, -1.2), (420, 1.2), (300, 2.5))],
                           fill=(235, 235, 235))              # hour marks
        wx, wy = at(400, 90)
        dr.rectangle([wx - 45, wy - 32, wx + 45, wy + 32], fill=(230, 230, 230))   # window frame
        for draw, fill in ((dr, (255, 0, 255)), (da, 0)):
            draw.rectangle([wx - 33, wy - 22, wx + 33, wy + 22], fill=fill)          # clear window
            draw.ellipse([cx - 40, cy - 40, cx + 40, cy + 40], fill=fill)           # clear centre hole
        Image.merge("RGBA", (*rgb.split(), alpha)).save(os.path.join(tmp, "cutout.png"))
        res = os.path.join(tmp, "out.jpg")
        out["direct"] = SW.swap(os.path.join(tmp, "watch.jpg"), os.path.join(tmp, "cutout.png"),
                                {"cutout": True}, res)
        if out["direct"].get("ok"):
            a = np.asarray(Image.open(res).convert("RGB")).astype(int)
            mag = (a[..., 0] > 200) & (a[..., 1] < 90) & (a[..., 2] > 200)
            out["magenta_px"] = int(mag.sum())
            rr = out["direct"]["dial_circle"]["r"]
            tr = SW.TRACK_AT * rr
            # minute 1 (6 deg): a bright dot at the track radius, the face inside it
            t = math.radians(6)
            box = a[int(480 - tr * math.cos(t)) - 3:int(480 - tr * math.cos(t)) + 4,
                    int(450 + tr * math.sin(t)) - 3:int(450 + tr * math.sin(t)) + 4]
            out["dot_max"] = int(box.min(-1).max())
            out["face_px"] = a[int(480 - 0.8 * tr * math.cos(t)), int(450 + 0.8 * tr * math.sin(t))].tolist()
            out["hand_px"] = a[400, 450].tolist()
        # through a job folder, as the server calls it
        job = os.path.join(tmp, "jobs", "7")
        os.makedirs(job)
        Image.new("RGB", (400, 400), (128, 126, 122)).save(os.path.join(job, "sheet.jpg"))
        SW.CUTOUT_ROOT = os.path.join(tmp, "sheets")
        os.makedirs(os.path.join(SW.CUTOUT_ROOT, "1"))
        shutil.copyfile(os.path.join(tmp, "cutout.png"), os.path.join(SW.CUTOUT_ROOT, "1", "cutout-4.png"))
        for n in (5, 4):                      # dial 5 has no cutout; dial 4 does, and stays
            with open(os.path.join(job, "dial.json"), "w") as fh:
                json.dump({"sheet_id": 1, "n": n, "file": "dial-%d.jpg" % n,
                           "fx": 0.5, "fy": 0.5, "fr": 0.2}, fh)
            out["path_%d" % n] = SW._cutout_path(os.path.join(job, "sheet.jpg"), {"fx": 0.5})
        out["via_job"] = SW.swap(os.path.join(tmp, "watch.jpg"), os.path.join(job, "sheet.jpg"),
                                 {"fx": 0.5, "fy": 0.5, "fr": 0.2}, os.path.join(tmp, "out2.jpg"))
        out["root"] = SW.CUTOUT_ROOT
        print(json.dumps(out))
    """)

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        script = os.path.join(cls.tmp.name, "probe.py")
        with open(script, "w") as fh:
            fh.write(cls.SCRIPT)
        proc = subprocess.run([IMAGING_PY, script, cls.tmp.name],
                              capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            raise AssertionError(proc.stderr[-2000:])
        cls.out = json.loads(proc.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_cutout_goes_in_sized_by_its_track(self):
        rep = self.out["direct"]
        self.assertTrue(rep.get("ok"), rep)
        ld = rep["loose_dial"]
        self.assertEqual(ld["how"], "cutout")
        self.assertGreaterEqual(ld["dots"], 40)
        self.assertAlmostEqual(ld["squash"], 1 / 0.96, delta=0.01)
        self.assertLess(abs(ld["turn"]), 1.5)
        self.assertTrue(ld["window"])
        self.assertGreater(self.out["dot_max"], 180)        # a dot where the track should be
        r, g, b = self.out["face_px"]
        self.assertGreater(g, r + 30)                       # emerald face inside it
        self.assertGreater(g, b + 20)

    def test_nothing_of_the_backdrop_shows_and_the_rest_stays(self):
        rep = self.out["direct"]
        self.assertEqual(self.out["magenta_px"], 0)
        self.assertEqual(rep["outside_changed_px"], 0)
        self.assertGreater(min(self.out["hand_px"]), 200)   # the hour hand, kept

    def test_a_job_takes_its_dials_cutout_when_there_is_one(self):
        self.assertIsNone(self.out["path_5"])               # no cutout: the sheet photo's crop
        self.assertEqual(self.out["path_4"], os.path.join(self.out["root"], "1", "cutout-4.png"))
        rep = self.out["via_job"]
        self.assertTrue(rep.get("ok"), rep)
        self.assertEqual(rep["loose_dial"]["how"], "cutout")


class QueueTests(unittest.TestCase):
    """The batch queue on a throwaway database: one row per picture, oldest
    first, nothing written when a batch is refused, and a restart that only
    re-queues what costs nothing to make again."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (L.DB, L.ROOT, L._schema_ready, L._kick)
        L.DB = os.path.join(self.tmp.name, "t.db")
        L.ROOT = os.path.join(self.tmp.name, "cw")
        L._schema_ready = False
        L._kick = lambda: None                            # no worker in tests

    def tearDown(self):
        L.DB, L.ROOT, L._schema_ready, L._kick = self.saved
        self.tmp.cleanup()

    def _job(self, status="queued", code=True):
        conn = L.db()
        try:
            jid = conn.execute("INSERT INTO colourways (mode, base_kind, status) VALUES ('dial','upload',?)",
                               (status,)).lastrowid
            conn.commit()
        finally:
            conn.close()
        os.makedirs(L.job_dir(jid), exist_ok=True)
        if code:
            with open(os.path.join(L.job_dir(jid), "dial.json"), "w") as fh:
                fh.write("{}")
        return jid

    def test_oldest_first_and_only_once(self):
        a, b = self._job(), self._job()
        self.assertEqual(L._claim_next(), a)
        self.assertEqual(L.job_row(a)["status"], "working")
        self.assertEqual(L._claim_next(), b)
        self.assertIsNone(L._claim_next())

    def test_a_queued_one_can_be_taken_out_but_not_a_working_one(self):
        q, w = self._job(), self._job("working")
        L.discard(q)
        self.assertIsNone(L.job_row(q))
        with self.assertRaises(L.ColourwayError):
            L.discard(w)
        self.assertIsNotNone(L.job_row(w))

    def test_restart_requeues_code_and_fails_engine_pictures(self):
        code, engine = self._job("working"), self._job("working", code=False)
        L.recover_stuck()
        self.assertEqual(L.job_row(code)["status"], "queued")
        self.assertEqual(L.job_row(engine)["status"], "failed")

    def test_too_many_is_refused_before_anything_is_written(self):
        conn = L.db()
        try:
            sid = conn.execute("INSERT INTO colourway_sheets (dials) VALUES (?)",
                               (json.dumps([{"n": i, "file": f"dial-{i}.jpg", "colour": "Red"}
                                            for i in range(1, 7)]),)).lastrowid
            conn.commit()
        finally:
            conn.close()
        spec = {"mode": "dial", "bases": [{"upload": "x"}] * 5,
                "dials": [{"sheet_id": sid, "n": n} for n in range(1, 6)]}
        with self.assertRaises(L.ColourwayError) as ctx:
            L.start_batch(spec, "test")
        self.assertIn("25 pictures", str(ctx.exception))
        conn = L.db()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM colourways").fetchone()[0], 0)
        finally:
            conn.close()

    def _old_dial_job(self, crop):
        jid = self._job("made", code=False)
        for name, data in (("base.jpg", b"base"), ("look.jpg", crop)):
            with open(os.path.join(L.job_dir(jid), name), "wb") as fh:
                fh.write(data)
        return jid

    def _sheet(self, crop):
        conn = L.db()
        try:
            sid = conn.execute("INSERT INTO colourway_sheets (dials) VALUES (?)", (json.dumps(
                [{"n": 1, "file": "dial-1.jpg", "colour": "Purple", "fx": 0.2, "fy": 0.3, "fr": 0.1}]),)).lastrowid
            conn.commit()
        finally:
            conn.close()
        os.makedirs(L.sheet_dir(sid), exist_ok=True)
        for name, data in (("dial-1.jpg", crop), ("sheet.jpg", b"sheet")):
            with open(os.path.join(L.sheet_dir(sid), name), "wb") as fh:
                fh.write(data)
        return sid

    def test_an_old_dial_job_is_found_again_and_made_in_code(self):
        sid = self._sheet(b"the purple dial")
        jid = self._old_dial_job(b"the purple dial")
        L.retry_job(jid, None, "test")
        self.assertEqual(L.job_row(jid)["status"], "queued")
        with open(os.path.join(L.job_dir(jid), "dial.json")) as fh:
            self.assertEqual(json.load(fh)["sheet_id"], sid)

    def test_an_old_dial_job_whose_dial_is_gone_is_refused_and_left_alone(self):
        self._sheet(b"another dial")
        jid = self._old_dial_job(b"the purple dial")
        with self.assertRaises(L.ColourwayError) as ctx:
            L.retry_job(jid, None, "test")
        self.assertIn("Pick the watch and the dial again", str(ctx.exception))
        self.assertEqual(L.job_row(jid)["status"], "made")
        self.assertFalse(os.path.exists(os.path.join(L.job_dir(jid), "dial.json")))

    def test_a_missing_dial_or_watch_is_refused(self):
        with self.assertRaises(L.ColourwayError):
            L.start_batch({"mode": "dial", "bases": [], "dials": []}, "test")
        with self.assertRaises(L.ColourwayError):
            L.start_batch({"mode": "dial", "bases": [{"upload": "x"}],
                           "dials": [{"sheet_id": 99, "n": 1}]}, "test")


if __name__ == "__main__":
    unittest.main()
