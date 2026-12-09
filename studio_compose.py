#!/usr/bin/env python3
"""Labs Studio compositor — turns a build spec into a PNG.

Runs under venv-imaging (Pillow/numpy live there, this box's system python has
neither). studio_lib.py shells out to it, the same split board_lib uses for
thumbnails.

The geometry is a direct port of the live configurator's stage CSS
(/var/www/ops/configurator-v2.html), so an export matches what the customer
sees in the browser. A CSS transform percentage is relative to the element's
own box, which is why each layer carries its own tx/ty rather than a shared
anchor:

    x = cx * W - tx * layer_w
    y = cy * H - ty * layer_h

Source layers are 800x800 RGBA. Exports above ~1600px upscale and go soft.
"""
import argparse
import json
import math
import os
import sys

import numpy as np
from PIL import Image, ImageFilter

LAYERS_DIR = "/var/www/ops/cfg-assets/layers"
SOURCE_PX = 800

# Per-family stage geometry. Adding a family is data, not code.
FAMILIES = {
    "SEIJUST": {
        "order": ["strap", "case", "dial", "hands", "secondhand"],
        # scale/cx/cy/tx/ty as fractions. scale None means full frame.
        "layers": {
            "strap":      {"scale": None},
            "case":       {"scale": None},
            "dial":       {"scale": 0.39, "cx": 0.49, "cy": 0.445, "tx": 0.50, "ty": 0.50},
            "hands":      {"scale": 0.30, "cx": 0.49, "cy": 0.445, "tx": 0.51, "ty": 0.68},
            "secondhand": {"scale": 0.35, "cx": 0.49, "cy": 0.445, "tx": 0.57, "ty": 0.43},
        },
        # Dial physics, from the standing dial-logo brief. Drives logo scale.
        "dial_mm": 28.5,
        "logo_mm": (7.0, 3.5),
        # Logo sits under the 12 index: fraction of dial diameter from dial top.
        "logo_top_frac": 0.26,
    },
}

BACKGROUNDS = ("configurator", "white", "transparent", "warm")


def _stage_background(size, kind):
    """Paint the stage backdrop at `size` px square."""
    if kind == "transparent":
        return Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if kind == "white":
        return Image.new("RGBA", (size, size), (255, 255, 255, 255))

    # "configurator" and "warm" reproduce the live stage:
    #   radial-gradient(circle at 50% 42%, #ffffff 0%, #f1ede4 78%)
    # Vectorised: a python pixel loop is 2.5M iterations at 1600px.
    inner = np.array([255.0, 255.0, 255.0])
    outer = np.array([241.0, 237.0, 228.0])
    cx, cy = 0.5 * size, 0.42 * size
    # A CSS circle gradient without an explicit size ends at the farthest corner.
    far = max(math.hypot(cx - x, cy - y) for x in (0, size) for y in (0, size))
    stop = 0.78 * far

    yy, xx = np.mgrid[0:size, 0:size]
    d = np.hypot(xx + 0.5 - cx, yy + 0.5 - cy)
    t = np.clip(d / stop, 0.0, 1.0)[..., None]
    rgb = inner + (outer - inner) * t
    arr = np.empty((size, size, 4), dtype=np.uint8)
    arr[..., :3] = np.rint(rgb).astype(np.uint8)
    arr[..., 3] = 255
    return Image.fromarray(arr, "RGBA")


def _ground_shadow(size):
    """The stage's ::before ellipse: left 24%, right 24%, bottom 5%, height 4.5%.

    CSS paints radial-gradient(closest-side, rgba(28,26,23,.22), transparent)
    inside that box, so alpha falls off with the normalised elliptical radius
    rather than being flat, then blur(3px) softens it. The blur scales with the
    canvas because 3px is relative to the CSS reference stage width.
    """
    x0, x1 = 0.24 * size, 0.76 * size
    h = 0.045 * size
    y1 = size - 0.05 * size
    y0 = y1 - h
    ecx, ecy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    rx, ry = (x1 - x0) / 2.0, h / 2.0

    yy, xx = np.mgrid[0:size, 0:size]
    with np.errstate(invalid="ignore"):
        r = np.hypot((xx + 0.5 - ecx) / rx, (yy + 0.5 - ecy) / ry)
    alpha = np.clip(1.0 - r, 0.0, 1.0) * (0.22 * 255.0)

    mask = Image.fromarray(np.rint(alpha).astype(np.uint8), "L")
    mask = mask.filter(ImageFilter.GaussianBlur(3.0 * size / 300.0))
    tint = Image.new("RGBA", (size, size), (28, 26, 23, 255))
    tint.putalpha(mask)
    return tint


def _place(canvas, layer_img, rule, size):
    """Paste one layer per the ported CSS rule."""
    if rule.get("scale") is None:
        # inset:0; width/height 100%; object-fit:contain on a square source.
        img = layer_img.resize((size, size), Image.LANCZOS)
        canvas.alpha_composite(img, (0, 0))
        return

    side = max(1, round(rule["scale"] * size))
    img = layer_img.resize((side, side), Image.LANCZOS)
    x = round(rule["cx"] * size - rule["tx"] * side)
    y = round(rule["cy"] * size - rule["ty"] * side)
    canvas.alpha_composite(img, (x, y))


def _place_logo(canvas, logo_path, fam, size):
    """Stamp the dial mark at true print scale.

    The brief caps the logo zone at 7 x 3.5 mm on a 28.5 mm dial. The dial
    renders at `scale` of the frame, so px/mm falls out of the frame size and
    the mark can never be drawn larger than it can actually be pad-printed.
    """
    dial_rule = fam["layers"]["dial"]
    dial_px = dial_rule["scale"] * size
    px_per_mm = dial_px / fam["dial_mm"]
    box_w = max(1, round(fam["logo_mm"][0] * px_per_mm))
    box_h = max(1, round(fam["logo_mm"][1] * px_per_mm))

    mark = Image.open(logo_path).convert("RGBA")
    # Fit inside the box without distorting the artwork.
    ratio = min(box_w / mark.width, box_h / mark.height)
    w = max(1, round(mark.width * ratio))
    h = max(1, round(mark.height * ratio))
    mark = mark.resize((w, h), Image.LANCZOS)

    dial_cx = dial_rule["cx"] * size - dial_rule["tx"] * dial_px + dial_px / 2.0
    dial_top = dial_rule["cy"] * size - dial_rule["ty"] * dial_px
    x = round(dial_cx - w / 2.0)
    y = round(dial_top + fam["logo_top_frac"] * dial_px)
    canvas.alpha_composite(mark, (x, y))
    return {"box_px": [box_w, box_h], "drawn_px": [w, h], "px_per_mm": round(px_per_mm, 3)}


def compose(spec, size=800, background="white", logo=None, shadow=True,
            layers_dir=LAYERS_DIR):
    """Composite a build spec into an RGBA image. Returns (image, report)."""
    family = spec.get("family", "SEIJUST")
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}")
    fam = FAMILIES[family]

    if background not in BACKGROUNDS:
        raise ValueError(f"unknown background {background!r}")

    canvas = _stage_background(size, background)
    if shadow and background != "transparent":
        canvas.alpha_composite(_ground_shadow(size))

    used, missing = {}, []
    for slot in fam["order"]:
        part = spec.get(slot)
        if not part:
            continue
        path = os.path.join(layers_dir, f"{slot}-{part}.webp")
        if not os.path.exists(path):
            missing.append(f"{slot}-{part}")
            continue
        with Image.open(path) as src:
            _place(canvas, src.convert("RGBA"), fam["layers"][slot], size)
        used[slot] = part

    report = {"family": family, "size": size, "background": background,
              "parts": used, "missing": missing}

    if logo:
        if not os.path.exists(logo):
            raise ValueError(f"logo not found: {logo}")
        report["logo"] = _place_logo(canvas, logo, fam, size)

    return canvas, report


def main():
    ap = argparse.ArgumentParser(description="Composite a Labs Studio build spec")
    ap.add_argument("--intake-dial", metavar="SRC",
                    help="turn a loose-dial photo into a library layer")
    ap.add_argument("--thumb", default=None, help="thumbnail path for intake")
    ap.add_argument("--spec", help="JSON build spec, or @path to a file")
    ap.add_argument("--size", type=int, default=800)
    ap.add_argument("--bg", default="white", choices=BACKGROUNDS)
    ap.add_argument("--logo", default=None, help="dial mark PNG (optional)")
    ap.add_argument("--no-shadow", action="store_true")
    ap.add_argument("--layers-dir", default=LAYERS_DIR)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    if args.intake_dial:
        print(json.dumps(intake_dial(args.intake_dial, args.out,
                                     size=args.size if args.size != 800 else SOURCE_PX,
                                     thumb_path=args.thumb)))
        return
    if not args.spec:
        ap.error("--spec is required unless --intake-dial is given")

    raw = args.spec
    if raw.startswith("@"):
        with open(raw[1:]) as fh:
            raw = fh.read()
    spec = json.loads(raw)

    img, report = compose(spec, size=args.size, background=args.bg,
                          logo=args.logo, shadow=not args.no_shadow,
                          layers_dir=args.layers_dir)
    tmp = args.out + ".part"
    img.save(tmp, "PNG")
    os.replace(tmp, args.out)
    report["out"] = args.out
    print(json.dumps(report))




# ---------------------------------------------------------------------------
# Part intake
# ---------------------------------------------------------------------------
#
# A dial layer is an inscribed disc filling the whole 800x800 frame, centred
# at 399.5,399.5 (measured off the existing library: 79.2% alpha coverage,
# which is pi/4). Intake therefore has one job: find the dial disc in a
# supplier photo, crop it square, and mask it to that circle.
#
# Supplier dial photos are the easy case. They are shot flat, straight on,
# centred, on a plain background, which is exactly what background removal and
# a circle fit want. Wrist shots and angled photos are not intake material and
# are rejected rather than silently producing a skewed layer.

def _alpha_from_rembg(path):
    """Cut the part out of its background. Returns an RGBA image or None."""
    try:
        from rembg import remove
    except ImportError:
        return None
    with Image.open(path) as src:
        return remove(src.convert("RGBA"))


def _largest_blob(alpha):
    """Keep only the biggest connected object in a cut-out.

    Real supplier dial photos are rarely just the dial: they carry a seller
    watermark in one corner and two small lume-demo insets in another. Fitting
    a circle to everything rembg kept drags the centre off the dial and
    inflates the radius, so isolate the dial first and drop the rest.
    """
    from scipy import ndimage

    mask = np.asarray(alpha, dtype=np.float32) / 255.0 > 0.5
    if not mask.any():
        return alpha, 1
    labels, count = ndimage.label(mask)
    if count <= 1:
        return alpha, count
    sizes = ndimage.sum(mask, labels, range(1, count + 1))
    keep = int(np.argmax(sizes)) + 1
    arr = np.asarray(alpha, dtype=np.uint8).copy()
    arr[labels != keep] = 0
    return Image.fromarray(arr, "L"), count


def _fit_disc(alpha, min_fill=0.15):
    """Fit the dial circle to a cut-out alpha channel.

    Uses the alpha centroid and the equivalent-area radius rather than the
    bounding box: a lume plot or a stray speck outside the dial would inflate
    a bbox, but barely moves an area-derived radius.
    """
    a = np.asarray(alpha, dtype=np.float32) / 255.0
    total = float(a.sum())
    if total <= 0 or (a > 0.5).mean() < min_fill:
        return None
    yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]]
    cx = float((xx * a).sum() / total)
    cy = float((yy * a).sum() / total)
    r = math.sqrt(total / math.pi)
    return cx, cy, r


def _roundness(alpha, cx, cy, r):
    """How much of the fitted circle the cut-out actually fills.

    A real loose dial scores near 1.0. An angled or occluded photo, or a whole
    assembled watch, scores low, which is the signal to reject it.
    """
    a = np.asarray(alpha, dtype=np.float32) / 255.0
    yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]]
    inside = np.hypot(xx - cx, yy - cy) <= r
    if not inside.any():
        return 0.0
    covered = float(a[inside].mean())
    outside = float(a[~inside].sum() / max(a.sum(), 1e-6))
    return covered * (1.0 - outside)


def intake_dial(src_path, out_path, size=SOURCE_PX, thumb_path=None,
                min_roundness=0.75, feather=1.5):
    """Turn a loose-dial photo into a library layer. Returns a report dict."""
    cut = _alpha_from_rembg(src_path)
    if cut is None:
        raise RuntimeError("rembg is not available in this environment")

    solo, blobs = _largest_blob(cut.getchannel("A"))
    cut.putalpha(solo)

    fit = _fit_disc(solo)
    if not fit:
        raise ValueError("no part found in that image")
    cx, cy, r = fit
    score = _roundness(solo, cx, cy, r)
    if score < min_roundness:
        raise ValueError(
            "that photo does not look like a loose dial shot straight on "
            f"(roundness {score:.2f}). Use a flat, centred part photo.")

    # Crop the fitted circle's bounding square, padding if it runs off frame.
    left, top = int(round(cx - r)), int(round(cy - r))
    side = int(round(r * 2))
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.alpha_composite(cut, (-left, -top))
    square = square.resize((size, size), Image.LANCZOS)

    # Mask to the inscribed disc so the layer matches the library convention.
    yy, xx = np.mgrid[0:size, 0:size]
    d = np.hypot(xx + 0.5 - size / 2.0, yy + 0.5 - size / 2.0)
    edge = size / 2.0
    mask = np.clip((edge - d) / max(feather, 0.01), 0.0, 1.0)
    arr = np.asarray(square, dtype=np.float32)
    arr[..., 3] = np.minimum(arr[..., 3], mask * 255.0)
    layer = Image.fromarray(np.rint(arr).astype(np.uint8), "RGBA")

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    tmp = out_path + ".part"
    layer.save(tmp, "WEBP", lossless=True, quality=100)
    os.replace(tmp, out_path)

    report = {"out": out_path, "roundness": round(score, 3),
              "objects_found": blobs,
              "source_disc": {"cx": round(cx, 1), "cy": round(cy, 1),
                              "r": round(r, 1)},
              "size": size}
    if thumb_path:
        os.makedirs(os.path.dirname(thumb_path) or ".", exist_ok=True)
        th = layer.copy()
        th.thumbnail((160, 160), Image.LANCZOS)
        ttmp = thumb_path + ".part"
        th.save(ttmp, "WEBP", quality=88)
        os.replace(ttmp, thumb_path)
        report["thumb"] = thumb_path
    return report


if __name__ == "__main__":
    sys.exit(main())
