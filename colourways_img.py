#!/usr/bin/env python3
"""Colourways: the picture work. Runs under venv-imaging (Pillow, numpy, scipy).

The server runs on system Python, which has none of those, so colourways_lib
calls this file as a subprocess and reads one JSON object back from stdout.

  dials  <sheet> <outdir>               find every loose dial in a photo
  tap    <sheet> <fx> <fy> <outdir> <n> the dial under a tapped point
  prep   <base> <dial|look> <out.jpg>   the square the image model is shown
  finish <base> <frame> <answer> <dial|look> <out.jpg>
                                        put the model's answer back into the
                                        original photo, changed part only
  swap   <base> <sheet> <dial-json> <out.jpg>
                                        the dial swap done in code, no image
                                        model (colourways_swap.py)
  tidy   <in> <out.jpg>                 an upload, upright, sRGB, a sane size
  thumb  <in> <out.jpg> <px>

Why the answer is pasted back rather than used whole: an image model redraws
everything it is shown, a little softer and a little different each time. The
case, bracelet, backdrop and watermark of a product photo must not drift from
one colourway to the next, so only the part the model was asked to change is
taken from it and every other pixel stays the original.
"""
import json
import math
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageOps
from scipy import ndimage as ndi

WORK = 640          # dial finding runs on a copy this many pixels on the long side
MODEL_PX = 1024     # the square handed to the image model
DIAL_PX = 768       # a dial crop

COLOUR_HUES = [(15, "Red"), (40, "Orange"), (65, "Yellow"), (165, "Green"),
               (200, "Turquoise"), (243, "Blue"), (295, "Purple"),
               (335, "Pink"), (361, "Red")]


# ------------------------------------------------------------------ helpers
def _open(path):
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        flat = Image.new("RGB", im.size, (255, 255, 255))
        flat.paste(im, (0, 0), im)
        return flat
    return im.convert("RGB")


def _to_srgb(src, im):
    """A photo carrying a colour profile other than sRGB (a phone's Display
    P3, say) converted to sRGB. Saving drops the profile, and the colour maths
    here reads every pixel as sRGB, so without this a P3 photo of a dial would
    come out less saturated than it is."""
    icc = src.info.get("icc_profile")
    if not icc:
        return im
    try:
        import io
        from PIL import ImageCms
        prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        if "srgb" in ImageCms.getProfileDescription(prof).lower().replace(" ", ""):
            return im
        return ImageCms.profileToProfile(im, prof, ImageCms.createProfile("sRGB"), outputMode="RGB")
    except Exception:
        return im


def _save_jpeg(im, path, quality=95, icc=None):
    tmp = path + ".part"
    extra = {"icc_profile": icc} if icc else {}
    im.convert("RGB").save(tmp, "JPEG", quality=quality, subsampling=0, **extra)
    os.replace(tmp, path)


def _lum(a):
    return a @ np.array([0.299, 0.587, 0.114], np.float32)


def _hue(rgb):
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    return (np.degrees(np.arctan2(np.sqrt(3) * (g - b), 2 * r - g - b)) + 360) % 360


def _edge(gray, sigma=1.5):
    g = ndi.gaussian_filter(gray, sigma)
    return np.hypot(ndi.sobel(g, 0), ndi.sobel(g, 1))


def _border(a):
    b = max(4, a.shape[1] // 50)
    return np.concatenate([a[:b].reshape(-1, 3), a[-b:].reshape(-1, 3),
                           a[:, :b].reshape(-1, 3), a[:, -b:].reshape(-1, 3)])


def colour_name(px):
    """A plain colour word for a set of RGB pixels (0-255)."""
    px = np.asarray(px, np.float32).reshape(-1, 3) / 255.0
    if not len(px):
        return ""
    mx, mn = px.max(1), px.min(1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    V, S = float(np.median(mx)), float(np.median(sat))
    if S < 0.16:
        return "White" if V > 0.72 else ("Silver" if V > 0.5 else
                                         ("Grey" if V > 0.28 else "Black"))
    if V < 0.2 and S < 0.45:
        return "Black"
    col = px[sat >= np.percentile(sat, 60)]
    r, g, b = col.mean(0)
    hue = (math.degrees(math.atan2(math.sqrt(3) * (g - b), 2 * r - g - b)) + 360) % 360
    name = next(n for lim, n in COLOUR_HUES if hue < lim)
    if name == "Orange" and V < 0.45:
        name = "Brown"
    if name == "Yellow" and S < 0.5:
        name = "Champagne"
    return name


def _disc_pixels(a, cx, cy, r, lo=0.12, hi=0.86):
    """Pixels of the dial surface: a band that skips the centre pinion and rim."""
    h, w = a.shape[:2]
    yy, xx = np.ogrid[:h, :w]
    d = np.hypot(xx - cx, yy - cy)
    return a[(d >= r * lo) & (d <= r * hi)]


# -------------------------------------------------------------- dial finding
def _snap(edge, cx, cy, r0, search=0.05, rmin=0.95, rmax=1.05):
    """Best circle near (cx, cy, r0): the one whose rim sits on the strongest
    edge all the way round. A low percentile rather than the mean, because a
    rim is strong everywhere and a pen line or a marker only in one place."""
    h, w = edge.shape
    ang = np.linspace(0, 2 * np.pi, 96, endpoint=False)
    ca, sa = np.cos(ang), np.sin(ang)
    best = (-1.0, cx, cy, r0)
    span = max(1.0, r0 * search)
    for step in (span / 3, span / 9, span / 27):
        _, bx, by, br = best
        grow = step * 3 / span
        for dx in np.arange(-3, 4) * step:
            for dy in np.arange(-3, 4) * step:
                x0, y0 = bx + dx, by + dy
                for r in np.linspace(max(6, br * (1 - (1 - rmin) * grow)),
                                     br * (1 + (rmax - 1) * grow), 9):
                    xs = x0 + r * ca
                    ys = y0 + r * sa
                    ok = (xs >= 0) & (xs < w - 1) & (ys >= 0) & (ys < h - 1)
                    if ok.sum() < 80:
                        continue
                    score = float(np.percentile(
                        edge[ys[ok].astype(int), xs[ok].astype(int)], 35))
                    if score > best[0]:
                        best = (score, x0, y0, r)
    return best


def _wide(edge, cx, cy, r0, lo=0.9, hi=1.6):
    """A slower look further out, for a pale dial the colour mask only half saw."""
    h, w = edge.shape
    ang = np.linspace(0, 2 * np.pi, 96, endpoint=False)
    ca, sa = np.cos(ang), np.sin(ang)
    best = (-1.0, cx, cy, r0)
    offs = np.arange(-6, 7) * r0 * 0.05
    for r in np.linspace(r0 * lo, r0 * hi, 29):
        for dx in offs:
            for dy in offs:
                xs = cx + dx + r * ca
                ys = cy + dy + r * sa
                ok = (xs >= 0) & (xs < w - 1) & (ys >= 0) & (ys < h - 1)
                if ok.sum() < 90:
                    continue
                sc = float(np.percentile(
                    edge[ys[ok].astype(int), xs[ok].astype(int)], 35))
                if sc > best[0]:
                    best = (sc, cx + dx, cy + dy, r)
    return _snap(edge, best[1], best[2], best[3], search=0.04, rmin=0.97, rmax=1.03)


def _rim(mask, cx, cy, r0):
    """Fit a rim from where rays leaving the centre first exit the mask."""
    h, w = mask.shape
    ang = np.linspace(0, 2 * np.pi, 144, endpoint=False)
    for _ in range(3):
        rs = np.arange(max(2, r0 * 0.5), r0 * 1.7, 1.0)
        if len(rs) < 6:
            break
        xs = (cx + np.outer(rs, np.cos(ang))).round().astype(int)
        ys = (cy + np.outer(rs, np.sin(ang))).round().astype(int)
        ok = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
        inside = np.zeros(xs.shape, bool)
        inside[ok] = mask[ys[ok], xs[ok]]
        out3 = ~inside[:-2] & ~inside[1:-1] & ~inside[2:]
        first = np.where(out3.any(0), out3.argmax(0), len(rs) - 1)
        exits = rs[first]
        R = np.percentile(exits, 35)
        good = np.abs(exits - R) < 0.07 * R
        if good.sum() < 20:
            break
        px = cx + exits[good] * np.cos(ang[good])
        py = cy + exits[good] * np.sin(ang[good])
        A = np.c_[2 * px, 2 * py, np.ones(len(px))]
        sol, *_ = np.linalg.lstsq(A, px ** 2 + py ** 2, rcond=None)
        cx, cy = float(sol[0]), float(sol[1])
        r0 = math.sqrt(max(1.0, sol[2] + cx * cx + cy * cy))
    return cx, cy, r0


def _small(im):
    W, H = im.size
    s = WORK / max(W, H)
    return im.resize((max(1, round(W * s)), max(1, round(H * s))), Image.LANCZOS), s


def _sheet_maps(im):
    sm, s = _small(im)
    a = np.asarray(sm).astype(np.float32)
    border = _border(a)
    bg = np.median(border, axis=0)
    blur = ndi.gaussian_filter(a, (3, 3, 0))
    d = np.sqrt(((blur - bg) ** 2).sum(-1))
    spread = np.percentile(np.sqrt(((border - bg) ** 2).sum(-1)), 90)
    mask = d > max(38, spread * 1.6)
    k = max(3, a.shape[1] // 70)
    st = ndi.generate_binary_structure(2, 1)
    mask = ndi.binary_opening(mask, st, iterations=k)
    mask = ndi.binary_fill_holes(ndi.binary_closing(mask, st, iterations=k))
    return a, s, mask, _edge(a.mean(-1))


def find_dials(im):
    """Every loose dial in a photo of several, as circles in photo pixels.

    Dials that touch each other merge into one blob, so blobs are not trusted:
    the centre of each disc is a peak in the distance-to-background map, which
    survives touching, and the rim is then fitted and snapped to its edge.
    """
    a, s, mask, edge = _sheet_maps(im)
    h, w = mask.shape
    dt = ndi.distance_transform_edt(mask)
    rlo = 0.05 * min(w, h)
    peaks = (dt == ndi.maximum_filter(dt, size=int(rlo * 2) | 1)) & (dt >= rlo)
    cand = sorted(((dt[y, x], x, y) for y, x in zip(*np.nonzero(peaks))), reverse=True)
    out, kept = [], []

    def taken(x, y):
        return any((x - kx) ** 2 + (y - ky) ** 2 < (0.8 * kr) ** 2 for kx, ky, kr in kept)

    yy, xx = np.ogrid[:h, :w]
    for r, x, y in cand[:40]:
        if taken(x, y):
            continue
        fx, fy, fr = _rim(mask, float(x), float(y), float(r))
        sc, cx, cy, cr = _snap(edge, fx, fy, fr)
        by_edge = False
        if sc < 45:
            wsc, wx, wy, wr = _wide(edge, fx, fy, fr)
            if wsc > 1.3 * sc and wsc >= 45:
                sc, cx, cy, cr, by_edge = wsc, wx, wy, wr, True
        if taken(cx, cy):
            continue
        disc = (xx - cx) ** 2 + (yy - cy) ** 2 <= (cr * 0.95) ** 2
        if disc.sum() == 0:
            continue
        if not by_edge and (mask & disc).sum() / disc.sum() < 0.85:
            continue
        kept.append((cx, cy, cr))
        out.append({"x": cx / s, "y": cy / s, "r": cr / s})
    if out:
        top = max(c["r"] for c in out)
        out = [c for c in out if c["r"] >= 0.55 * top][:12]
    rows = max(1.0, im.size[1] / 4)
    out.sort(key=lambda c: (round(c["y"] / rows), c["x"]))
    return out


def dial_at(im, fx, fy):
    """The dial under a tapped point, for when the automatic pass missed it."""
    W, H = im.size
    px, py = fx * W, fy * H
    hit = [c for c in find_dials(im) if math.hypot(c["x"] - px, c["y"] - py) <= c["r"]]
    if hit:
        return min(hit, key=lambda c: math.hypot(c["x"] - px, c["y"] - py))
    a, s, _mask, edge = _sheet_maps(im)
    best = None
    for frac in (0.07, 0.11, 0.17, 0.26):
        r0 = frac * min(a.shape[:2])
        sc, x, y, r = _wide(edge, px * s, py * s, r0, lo=0.7, hi=1.5)
        if math.hypot(x - px * s, y - py * s) <= r and (best is None or sc > best[0]):
            best = (sc, x, y, r)
    if not best or best[0] < 30:
        return None
    return {"x": best[1] / s, "y": best[2] / s, "r": best[3] / s}


def dial_crop(im, c, inset=0.985):
    """The dial alone on white, so nothing outside its rim reaches the model."""
    r = c["r"] * inset
    box = [round(c["x"] - r), round(c["y"] - r), round(c["x"] + r), round(c["y"] + r)]
    tile = im.crop(box).resize((DIAL_PX, DIAL_PX), Image.LANCZOS)
    m = Image.new("L", (DIAL_PX * 2, DIAL_PX * 2), 0)
    ImageDraw.Draw(m).ellipse([0, 0, DIAL_PX * 2 - 1, DIAL_PX * 2 - 1], fill=255)
    m = m.resize((DIAL_PX, DIAL_PX), Image.LANCZOS)
    out = Image.new("RGB", (DIAL_PX, DIAL_PX), (255, 255, 255))
    out.paste(tile, (0, 0), m)
    return out


def dial_clean(tile):
    """Paint out anything foreign lying over the rim (a pen line drawn on the
    photo, a neighbouring dial's edge) with the dial's own colour at that
    distance from the centre. Flat on purpose: a mirrored patch would carry
    text and markers across with it."""
    a = np.asarray(tile).astype(np.float32)
    n = a.shape[0]
    c = (n - 1) / 2.0
    yy, xx = np.mgrid[:n, :n]
    rad = np.hypot(xx - c, yy - c) / c
    ring = np.clip((rad * 40).astype(int), 0, 40)
    med = np.zeros((41, 3), np.float32)
    for i in range(41):
        sel = a[ring == i]
        med[i] = np.median(sel, axis=0) if len(sel) else 0
    base = med[ring]
    diff = np.sqrt(((a - base) ** 2).sum(-1))
    mx, mn = a.max(-1), a.min(-1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1), 0)
    bmx, bmn = base.max(-1), base.min(-1)
    bsat = np.where(bmx > 0, (bmx - bmn) / np.maximum(bmx, 1), 0)
    dh = np.abs(_hue(a) - _hue(base))
    dh = np.minimum(dh, 360 - dh)
    # Vivid, bright, and not the dial's own colour: a different hue, or colour
    # sitting on a part of the dial that has none.
    odd = ((diff > 70) & (sat > 0.45) & (mx > 150) & (rad <= 1.0)
           & ((dh > 40) | (bsat < 0.25) | (bmx < 70)))
    odd = ndi.binary_dilation(odd, iterations=max(2, n // 150))
    lab, k = ndi.label(odd)
    rimband = (rad > 0.9) & (rad <= 1.0)
    keep = np.zeros_like(odd)
    for i in range(1, k + 1):
        comp = lab == i
        if (comp & rimband).sum() > 12 and comp.sum() < 0.12 * n * n:
            keep |= comp
    if not keep.any():
        return tile
    soft = ndi.gaussian_filter(keep.astype(np.float32), 2.0)[..., None]
    out = a * (1 - soft) + base * soft
    out[rad > 1.0] = 255
    return Image.fromarray(out.clip(0, 255).astype(np.uint8))


def _dial_record(im, c, outdir, n):
    tile = dial_clean(dial_crop(im, c))
    name = f"dial-{n}.jpg"
    _save_jpeg(tile, os.path.join(outdir, name), quality=92)
    a = np.asarray(tile)
    half = (DIAL_PX - 1) / 2
    W, H = im.size
    return {"n": n, "file": name,
            "colour": colour_name(_disc_pixels(a, half, half, half)),
            "fx": round(c["x"] / W, 5), "fy": round(c["y"] / H, 5),
            "fr": round(c["r"] / W, 5)}


# ------------------------------------------------- what the model is shown
def head_frame(im, margin=1.12):
    """A square round the watch head. The widest circle that fits inside the
    watch's outline sits on the case, wherever the bracelet runs. None for a
    scene photo (wrist, stand), where there is no plain backdrop to read."""
    W, H = im.size
    s = 400 / max(W, H)
    sm = im.resize((max(1, round(W * s)), max(1, round(H * s))), Image.LANCZOS)
    a = np.asarray(sm).astype(np.float32)
    border = _border(a)
    bg = np.median(border, axis=0)
    if float(np.percentile(np.sqrt(((border - bg) ** 2).sum(-1)), 90)) > 28:
        return None
    d = np.sqrt(((ndi.gaussian_filter(a, (1.5, 1.5, 0)) - bg) ** 2).sum(-1))
    mask = ndi.binary_fill_holes(ndi.binary_closing(d > 14, iterations=3))
    lab, k = ndi.label(mask)
    if not k:
        return None
    sizes = ndi.sum(mask, lab, range(1, k + 1))
    mask = lab == (1 + int(np.argmax(sizes)))
    dt = ndi.distance_transform_edt(mask)
    y, x = np.unravel_index(int(np.argmax(dt)), dt.shape)
    r = float(dt[y, x])
    if r < 0.08 * min(a.shape[:2]):
        return None
    cx, cy = x / s, y / s
    half = min(r * margin / s, cx, cy, W - cx, H - cy)
    if half < 80:
        return None
    return [round(cx - half), round(cy - half), round(cx + half), round(cy + half)]


def full_frame(im):
    """The whole photo inside a square; the square may hang outside the photo."""
    W, H = im.size
    n = max(W, H)
    x0, y0 = -((n - W) // 2), -((n - H) // 2)
    return [x0, y0, x0 + n, y0 + n]


def frame_pixels(im, frame):
    """The photo seen through a frame, padded with the backdrop colour."""
    x0, y0, x1, y1 = frame
    n = x1 - x0
    bg = tuple(int(v) for v in np.median(_border(np.asarray(im).astype(np.float32)), axis=0))
    canvas = Image.new("RGB", (n, n), bg)
    canvas.paste(im, (-x0, -y0))
    return canvas


# ------------------------------------------------------------- paste-back
def _align(B, A_img, weight):
    """Line the model's answer up with the original on what should not have
    changed. Tries a few zooms, because a model sometimes returns the subject
    a touch larger or smaller; each is scored by its phase-correlation peak."""
    n = B.shape[0]
    eb = _edge(_lum(B), 1.2) * weight
    FB = np.fft.rfft2(eb)
    best = None
    for zoom in (1.0, 0.985, 1.015, 0.97, 1.03):
        m = max(8, round(n * zoom))
        if m == n:
            img = A_img
        else:
            # Zoom about the centre. Shrinking leaves a margin, which keeps the
            # unzoomed picture underneath rather than an invented border.
            img = A_img.copy()
            img.paste(A_img.resize((m, m), Image.LANCZOS), ((n - m) // 2, (n - m) // 2))
        A = np.asarray(img).astype(np.float32)
        R = FB * np.conj(np.fft.rfft2(_edge(_lum(A), 1.2) * weight))
        R /= np.maximum(np.abs(R), 1e-6)
        c = np.fft.irfft2(R, s=(n, n))
        py, px = np.unravel_index(int(np.argmax(c)), c.shape)
        peak = float(c[py, px])
        if py > n // 2:
            py -= n
        if px > n // 2:
            px -= n
        if best is None or peak > best[0]:
            best = (peak, zoom, int(px), int(py), A)
        if zoom == 1.0 and peak > 0.25 and abs(px) <= 1 and abs(py) <= 1:
            break                       # already sitting exactly on the original
    peak, zoom, dx, dy, A = best
    return np.roll(A, (dy, dx), axis=(0, 1)), {"zoom": zoom, "dx": dx, "dy": dy,
                                               "peak": round(peak, 3)}


def _dial_rim(B, cx, cy, r_eq, n):
    """The original photo's dial rim: the first full circle of strong edge at
    or just outside the patch the model changed. None when there is no such
    circle, which is what a square dial looks like here."""
    edge = _edge(_lum(B), 1.5)
    ang = np.linspace(0, 2 * np.pi, 180, endpoint=False)
    ca, sa = np.cos(ang), np.sin(ang)
    radii = np.arange(r_eq * 0.9, min(r_eq * 1.6, n / 2 - 3), 1.0)
    if len(radii) < 8:
        return None
    xs = (cx + np.outer(radii, ca)).round().astype(int).clip(0, n - 1)
    ys = (cy + np.outer(radii, sa)).round().astype(int).clip(0, n - 1)
    prof = ndi.gaussian_filter1d(np.percentile(edge[ys, xs], 35, axis=1), 1.5)
    peaks = [i for i in range(1, len(prof) - 1)
             if prof[i] >= prof[i - 1] and prof[i] >= prof[i + 1]]
    strong = [i for i in peaks if prof[i] >= 0.5 * prof.max()]
    if not strong:
        return None
    sc, x, y, r = _snap(edge, cx, cy, float(radii[strong[0]]),
                        search=0.06, rmin=0.97, rmax=1.03)
    if sc < 12:
        return None
    return float(x), float(y), float(r)


# --------------------------------------------------------- keeping the parts
def _surface(img, inside, R):
    """The dial's own colour round each pixel: a wide median, so the thin
    things on it (print, hands, markers, the date window) drop out."""
    s = max(1, int(round(R / 80)))
    small = img[::s, ::s]
    m = inside[::s, ::s]
    small = np.where(m[..., None], small, np.median(small[m], axis=0))
    win = max(9, int(round(R * 0.40 / s)) | 1)
    h, w = img.shape[:2]
    return np.stack([np.asarray(Image.fromarray(
        ndi.median_filter(small[..., c], size=win, mode="nearest").astype(np.float32), "F")
        .resize((w, h), Image.BILINEAR)) for c in range(3)], -1)


def _stand_out(img, surface):
    """How far each pixel is from the dial colour round it. Colour counts
    double, so grey steel on a blue dial stands out even where it is no
    brighter than the dial."""
    L, Ls = img.mean(-1, keepdims=True), surface.mean(-1, keepdims=True)
    chroma = (img - L) - (surface - Ls)
    return np.sqrt((L - Ls)[..., 0] ** 2 + 2.0 * (chroma ** 2).sum(-1))


def _keep_parts(B, A, cx, cy, R, strong=70.0):
    """Put the original dial's hands, markers, print and date window back over
    the model's answer, so a misspelt word or a redrawn hand never reaches the
    store: the model supplies only the dial surface. The parts' soft edges are
    moved from the old dial colour to the new one."""
    n = B.shape[0]
    pad = int(R) + 4
    x0, x1 = max(0, int(cx) - pad), min(n, int(cx) + pad + 1)
    y0, y1 = max(0, int(cy) - pad), min(n, int(cy) + pad + 1)
    b, a = B[y0:y1, x0:x1], A[y0:y1, x0:x1]
    yy, xx = np.mgrid[y0:y1, x0:x1]
    inside = np.hypot(xx - cx, yy - cy) < R * 0.965
    disc_area = float(inside.sum())
    if disc_area < 400:
        return A, {"used": False}
    s_old = _surface(b, inside, R)
    Lb, Ls = b.mean(-1), s_old.mean(-1)
    if float(np.median(Ls[inside])) >= 110:
        # Tuned on dark dials only. On a light dial the hands' shadows are
        # darker than the dial, like its print, and nothing here tells them
        # apart yet, so the model's own print is used until that is tested.
        return A, {"used": False, "why": "light dial"}
    s_new = _surface(a, inside, R)
    d_old, d_new = _stand_out(b, s_old), _stand_out(a, s_new)
    k = max(3, int(round(R / 40)) | 1)
    near_old = ndi.maximum_filter(d_old, size=k)
    near_new = ndi.maximum_filter(d_new, size=k)
    cover = np.clip(d_old / np.maximum(near_old, strong), 0, 1)
    # A part is something the model kept too: it stands out in the answer as
    # well, at the same place, with a little slack for a misspelt word. The
    # old dial's texture and shading changed with the colour, so they fail.
    slack = ndi.maximum_filter(d_new, size=max(5, int(round(R / 25)) | 1))
    M = (cover > 0.3) & (near_old >= strong) & (slack >= strong) & inside
    # On a dark dial the parts are the light things (steel, white print) and
    # the dark ones they enclose (the date numeral). Anything else darker than
    # the dial is shadow, and the model drew its own for its own hands.
    light = M & (Lb >= Ls)
    M = light | (M & ndi.binary_fill_holes(light))
    lab, count = ndi.label(M)
    sizes = ndi.sum(M, lab, range(1, count + 1)) if count else []
    keep = np.zeros_like(M)
    leave = np.zeros_like(M)
    tally = {"kept": 0, "unreadable": 0, "texture": 0, "large": 0}
    for i, size in enumerate(sizes, start=1):
        if size < 6:
            continue
        part = lab == i
        if size > 0.06 * disc_area:          # a sub-dial or a two-tone dial
            tally["large"] += 1
            continue
        core = part & (cover > 0.7)
        if not core.any():
            core = part
        ob, os_ = b[core].mean(0), s_old[core].mean(0)
        cb, cs = ob - ob.mean(), os_ - os_.mean()
        ncb, ncs = float(np.sqrt((cb ** 2).sum())), float(np.sqrt((cs ** 2).sum()))
        # Steel, white, black or gold; never a brighter patch of the old
        # colour, which is the dial's texture catching the light.
        if ncs > 12 and ncb > 0.5 * ncs and float((cb * cs).sum()) > 0.8 * ncb * ncs:
            tally["texture"] += 1
            continue
        # A part that would not read on the new colour (white print on a
        # white dial) is left as the model drew it.
        if _stand_out(ob[None], s_new[core].mean(0)[None])[0] < 45:
            tally["unreadable"] += 1
            leave |= part
            continue
        keep |= part
        tally["kept"] += 1
    share = float(keep.sum()) / disc_area
    info = {**tally, "share": round(share, 3)}
    if not tally["kept"] or share > 0.30:
        info["used"] = False
        return A, info
    # The model's own print and markers that do not sit on the original's (a
    # misspelt word, a marker drawn a touch larger) give way to the new surface.
    MA = (d_new / np.maximum(near_new, strong) > 0.3) & (near_new >= strong) & inside
    guard = ndi.binary_dilation(keep | leave, iterations=max(2, k // 2))
    erase = (ndi.binary_dilation(MA & ~guard, iterations=1) & inside
             & ~ndi.binary_dilation(keep, iterations=1))
    interior = ndi.binary_erosion(keep, iterations=2)
    cov = np.where(interior, 1.0, cover)
    parts = b + (1 - cov[..., None]) * (s_new - s_old)
    wk = ndi.gaussian_filter(ndi.binary_dilation(keep, iterations=1).astype(np.float32), 0.7)
    we = ndi.gaussian_filter(erase.astype(np.float32), 1.0)
    out = a * (1 - we[..., None]) + s_new * we[..., None]
    out = out * (1 - wk[..., None]) + parts * wk[..., None]
    A = A.copy()
    A[y0:y1, x0:x1] = out
    info.update({"used": True, "erased": round(float(erase.sum()) / disc_area, 3)})
    return A, info


def finish(base, frame, answer, mode, out_path, icc=None):
    """Composite the model's answer into the original. Returns a report dict;
    ok False means nothing was written and `why` says what went wrong."""
    B_img = frame_pixels(base, frame)
    n = B_img.size[0]
    B = np.asarray(B_img).astype(np.float32)
    yy, xx = np.mgrid[:n, :n]
    rad = np.hypot(xx - (n - 1) / 2, yy - (n - 1) / 2) / (n / 2)
    # Dial work is lined up on the ring outside the dial, which the model was
    # told to leave alone. A whole new look has no such ring, so use it all.
    weight = (rad > 0.72).astype(np.float32) if mode == "dial" else np.ones((n, n), np.float32)
    A, info = _align(B, answer.resize((n, n), Image.LANCZOS), weight)
    info["mode"] = mode
    if max(abs(info["dx"]), abs(info["dy"])) > n * 0.04:
        return {**info, "ok": False, "why": "moved"}

    blur = max(2.0, n / 220)
    diff = np.sqrt(((ndi.gaussian_filter(A, (blur, blur, 0))
                     - ndi.gaussian_filter(B, (blur, blur, 0))) ** 2).sum(-1))
    if mode == "look":
        alpha = np.clip((diff - 9) / 14, 0, 1)
        alpha = ndi.maximum_filter(alpha, size=max(3, n // 160) | 1)
        alpha = ndi.gaussian_filter(alpha, max(1.5, n / 400))
        share = float((alpha > 0.5).mean())
        if share < 0.01:
            return {**info, "ok": False, "why": "same"}
        info.update({"shape": "free", "share": round(share, 3)})
        dial_px = A[(alpha > 0.6) & (rad < 0.45)]
    else:
        changed = ndi.binary_opening(diff > 22, iterations=max(2, n // 200))
        lab, k = ndi.label(changed)
        if not k:
            return {**info, "ok": False, "why": "same"}
        q = n // 10
        centre = lab[n // 2 - q:n // 2 + q, n // 2 - q:n // 2 + q]
        ids = np.bincount(centre[centre > 0].ravel(), minlength=k + 1)
        if ids.max() == 0:
            pick = 1 + int(np.argmax(ndi.sum(changed, lab, range(1, k + 1))))
        else:
            pick = int(np.argmax(ids))
        blob = ndi.binary_fill_holes(
            ndi.binary_closing(lab == pick, iterations=max(3, n // 80)))
        area = float(blob.sum())
        share = area / (n * n)
        if not 0.06 < share < 0.78:
            return {**info, "ok": False, "why": "same" if share <= 0.06 else "everything",
                    "share": round(share, 3)}
        ys, xs = np.nonzero(blob)
        cy, cx = float(ys.mean()), float(xs.mean())
        r_eq = math.sqrt(area / math.pi)
        disc = (xx - cx) ** 2 + (yy - cy) ** 2 <= r_eq ** 2
        roundness = float((blob & disc).sum() / max(1.0, (blob | disc).sum()))
        info.update({"share": round(share, 3), "roundness": round(roundness, 3)})
        rim = _dial_rim(B, cx, cy, r_eq, n) if roundness > 0.6 else None
        if rim:
            # A round dial. The changed patch says where it is, but not how far
            # it reaches: going from navy to black barely changes the dark edge
            # of a dial, and a ring of the old colour would be left behind. So
            # the edge comes from the original photo's own dial rim.
            cx, cy, R = rim
            A, info["parts"] = _keep_parts(B, A, cx, cy, R)
            feather = max(2.0, n / 300)
            alpha = np.clip((R - np.hypot(xx - cx, yy - cy)) / feather + 0.5, 0, 1)
            info.update({"shape": "circle", "cx": round(cx / n, 4),
                         "cy": round(cy / n, 4), "r": round(R / n, 4)})
            dial_px = _disc_pixels(A, cx, cy, R)
        else:
            # Not round (a square or cushion dial): take what changed, and let
            # half-changed pixels blend in by how much they changed.
            near = ndi.binary_dilation(blob, iterations=max(3, n // 120))
            alpha = np.clip((diff - 7) / 12, 0, 1) * near
            alpha = np.maximum(alpha, ndi.binary_erosion(
                blob, iterations=max(2, n // 200)).astype(np.float32))
            alpha = ndi.gaussian_filter(alpha, max(1.5, n / 400))
            info["shape"] = "free"
            dial_px = A[blob]
    info["colour"] = colour_name(dial_px) if len(dial_px) else ""

    out = B * (1 - alpha[..., None]) + A * alpha[..., None]
    x0, y0 = frame[0], frame[1]
    final = base.copy()
    patch = Image.fromarray(out.clip(0, 255).astype(np.uint8))
    final.paste(patch, (x0, y0))        # PIL clips what hangs outside the photo
    _save_jpeg(final, out_path, 95, icc)
    info.update({"ok": True, "size": list(final.size)})
    return info


# ------------------------------------------------------------------- entry
def main(argv):
    cmd = argv[1]
    if cmd == "dials":
        im = _open(argv[2])
        os.makedirs(argv[3], exist_ok=True)
        dials = [_dial_record(im, c, argv[3], i + 1)
                 for i, c in enumerate(find_dials(im))]
        return {"w": im.size[0], "h": im.size[1], "dials": dials}
    if cmd == "tap":
        im = _open(argv[2])
        c = dial_at(im, float(argv[3]), float(argv[4]))
        if not c:
            return {"error": "no dial found there"}
        return {"dial": _dial_record(im, c, argv[5], int(argv[6]))}
    if cmd == "prep":
        im = _open(argv[2])
        frame = head_frame(im) if argv[3] == "dial" else None
        head = frame is not None
        frame = frame or full_frame(im)
        shown = frame_pixels(im, frame).resize((MODEL_PX, MODEL_PX), Image.LANCZOS)
        _save_jpeg(shown, argv[4], 95)
        return {"frame": frame, "size": list(im.size), "head": head}
    if cmd == "finish":
        src = Image.open(argv[2])
        icc = src.info.get("icc_profile")
        base = _open(argv[2])
        return finish(base, json.loads(argv[3]), _open(argv[4]), argv[5], argv[6], icc)
    if cmd == "swap":
        import colourways_swap
        return colourways_swap.swap(argv[2], argv[3], json.loads(argv[4]), argv[5])
    if cmd == "tidy":
        im = _to_srgb(Image.open(argv[2]), _open(argv[2]))
        im.thumbnail((2400, 2400), Image.LANCZOS)
        _save_jpeg(im, argv[3], 93)
        return {"size": list(im.size)}
    if cmd == "thumb":
        im = _open(argv[2])
        px = int(argv[4])
        im.thumbnail((px, px), Image.LANCZOS)
        _save_jpeg(im, argv[3], 86)
        return {"size": list(im.size)}
    return {"error": f"unknown command {cmd!r}"}


if __name__ == "__main__":
    try:
        print(json.dumps(main(sys.argv)))
    except Exception as exc:                     # one JSON object, always
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        sys.exit(1)
