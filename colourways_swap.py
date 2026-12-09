#!/usr/bin/env python3
"""Colourways: the dial swap done in code. Runs under venv-imaging (numpy,
scipy, Pillow); colourways_img.py's `swap` command calls swap() below.

What it does. The loose dial tapped on the dial-sheet photo goes into the
store watch photo in place of the watch's own dial, with no image model.
The watch keeps its hands and their cap, its logo under 12 (SEIKO, TLCO)
and its own date wheel, seen through the new dial's window. Everything
outside the dial stays exactly as it was, pixel for pixel.

How. The loose dial on the sheet is photographed at a slant: its minute
track (dots in a perfect circle) shows as an ellipse, and where the true
centre sits inside it gives the perspective, which is undone
(colourways_geom.rectify). Its turn is read from its hour marks, with its
date window saying which mark is 3 o'clock. A pen line or a neighbouring
dial lying over its edge is filled from the same dial turned by whole hours.

On the watch photo the visible dial edge and the hands' pivot are found,
and the loose dial is drawn into that circle, its centre on the pivot. The
hands are what joins the pivot along its own rays: their outlines, the long
narrow holes inside them, and print a hand runs over only as wide as the
hand. Inside a hand the photo stays as it is; at its edge the old dial is
taken out of the pixel and the new one put in (new = b + k (new dial - old
dial), k how much of the pixel was dial), so a soft edge or a shadow
carries over.

When it says no, in plain words, rather than making a bad picture:
  - no round dial in the watch photo, or a dial that is not round (tank,
    square, crash);
  - the loose dial's face cannot be traced on the sheet;
  - the hands cannot be told from the dial: none reaching MIN_HANDS_REACH
    of the way out, or what would be kept as hands covering more than
    MAX_HANDS_SHARE of the dial.
"""
import json
import math
import os
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps
from scipy import ndimage as ndi

import colourways_geom as G
import colourways_img as C

# The loose face's radius against the dial visible in the watch photo (the
# rehaut hides the face's outer edge): measured on the black Geometric store
# photo against the same loose dial, 4 Dec sheet.
SCALE = 1.0075
# Widest a hand gets across its own line, in dial radii (a Mercedes ring).
# Print a hand runs over is wider, and is kept only as wide as the hand.
WIDE_MAX = 0.17
# How far a ray looks to each side, in px: a polished hand's highlights and a
# thin hand a pixel off the pivot then still read as one run.
SIDE = 1.5
# A hand whose root by the cap is dark shows only from further out: it may
# start showing up to FAR_START R out, must then run on FAR_LEN R, and its
# band of rays be at most FAR_WIDTH R wide (18's hour hand: from 0.15 R).
FAR_START, FAR_LEN, FAR_WIDTH = 0.2, 0.15, 0.08
# The largest head a hand may carry, in R and in share of the dial's area
# (a snowflake's square: 0.26 R, 0.009).
TIP_SIZE, TIP_AREA = 0.3, 0.012
# The widest a hand's inside may look from the pivot at its outer end, in rad.
HOLLOW_SPREAD = 0.2
# Refusal lines, from 28 round watches (25 store photos, an upload, a
# screenshot, a TLCO photo; 5 Dec): the longest hand reaches 0.74 to 0.99 of
# the way out, and the hands cover 0.028 to 0.085 of the dial on the store
# photos, 0.110 on a 554 px upload whose hands cross its logo.
MIN_HANDS_REACH = 0.4
MAX_HANDS_SHARE = 0.2
# Premium cutouts (9 Dec). Where the cutout's minute-dot track goes, as a
# share of the visible dial radius, centred on the hands' pivot: measured on
# the four photos that carry this same dial (SEIJUST Geometric Black 0.855,
# Blue 0.858, Green 0.859, the Presage-dial upload 0.863).
TRACK_AT = 0.858
# The fewest minute dots a cutout's track is trusted on (the six: 41 to 46).
CUTOUT_MIN_DOTS = 24
# A cutout is square to the page; a turn read past this is a misread.
CUTOUT_MAX_TURN = 8.0
# Hand edges are unmixed (_matte) only on a dial at least this many px
# across from its centre: on store photos (dial r 220-325 px) it takes the
# old dial's rim off the hands; on small uploads (r 84-137 px, hands 4-6 px
# wide) too little of a hand's inside is left to read, and its edge frays.
MATTE_MIN_R = 200
LUM = np.array([0.2126, 0.7152, 0.0722], np.float32)


# ------------------------------------------------------------ colour maths
def to_lin(c):
    c = np.clip(c / 255.0, 0, 1)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def to_srgb(lin):
    lin = np.clip(lin, 0, 1)
    return 255.0 * np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)


_M = np.array([[0.4124564, 0.3575761, 0.1804375],
               [0.2126729, 0.7151522, 0.0721750],
               [0.0193339, 0.1191920, 0.9503041]], np.float32)
_MI = np.linalg.inv(_M).astype(np.float32)
_WP = np.array([0.95047, 1.0, 1.08883], np.float32)


def _f(t):
    return np.where(t > 216 / 24389, np.cbrt(t), (24389 / 27 * t + 16) / 116)


def _fi(t):
    return np.where(t ** 3 > 216 / 24389, t ** 3, (116 * t - 16) / (24389 / 27))


def lab(rgb_):
    xyz = to_lin(rgb_) @ _M.T / _WP
    fx, fy, fz = _f(xyz[..., 0]), _f(xyz[..., 1]), _f(xyz[..., 2])
    return np.stack([116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)], -1).astype(np.float32)


def rgb(lab_):
    L, a, b = lab_[..., 0], lab_[..., 1], lab_[..., 2]
    fy = (L + 16) / 116
    xyz = np.stack([_fi(fy + a / 500), _fi(fy), _fi(fy - b / 200)], -1) * _WP
    return to_srgb(xyz @ _MI.T).astype(np.float32)


def _dlin(srgb):
    """d(linear)/d(8-bit level) at an sRGB value (0..255)."""
    c = np.clip(srgb / 255.0, 0, 1)
    return np.where(c <= 0.04045, 1 / 12.92, 2.4 / 1.055 * ((c + 0.055) / 1.055) ** 1.4) / 255.0


def _de(a, b):
    d = a - b
    return np.sqrt(d[..., 0] ** 2 + 2 * (d[..., 1:] ** 2).sum(-1))

# ---------------------------------------------------------------- profiles
def ring_profile(field, cx, cy, R, mask, bins=96, upto=1.0):
    """Median of `field` over each thin ring, for ring radius 0..upto (in R)."""
    h, w = field.shape[:2]
    yy, xx = np.mgrid[:h, :w]
    rho = np.hypot(xx - cx, yy - cy) / R
    idx = np.clip((rho / upto * bins).astype(int), 0, bins)
    out = np.full((bins, field.shape[-1]), np.nan, np.float32)
    for i in range(bins):
        sel = (idx == i) & mask
        if sel.sum() >= 12:
            out[i] = np.median(field[sel], axis=0)
    # the middle is a hole on a loose dial and the hands' cap on a watch: hold
    # the colour of the first clean ring all the way in
    out[:int(math.ceil(0.12 / upto * bins))] = np.nan
    for c in range(out.shape[1]):
        col = out[:, c]
        ok = ~np.isnan(col)
        if ok.any():
            out[:, c] = np.interp(np.arange(bins), np.nonzero(ok)[0], col[ok])
    return out


def sample_profile(prof, rho, upto=1.0):
    bins = len(prof)
    t = np.clip(rho / upto * bins - 0.5, 0, bins - 1)
    i0 = np.floor(t).astype(int)
    i1 = np.minimum(i0 + 1, bins - 1)
    f = (t - i0)[..., None]
    return prof[i0] * (1 - f) + prof[i1] * f


def plain_surface(L, inside, R, cx, cy, hold=0.2):
    """A watch dial's plain colour (Lab) at each pixel: ring medians, held
    flat inside `hold` (hands and their shadows cover the middle), plus a
    smooth remainder for this photo's own light."""
    h, w = L.shape[:2]
    yy, xx = np.mgrid[:h, :w]
    rho = np.hypot(xx - cx, yy - cy) / R
    Q1 = ring_profile(L, cx, cy, R, inside & (rho >= hold), bins=128)
    res = L - sample_profile(Q1, rho)
    d = np.sqrt(res[..., 0] ** 2 + 2 * (res[..., 1:] ** 2).sum(-1))
    keep = inside & (d < max(10.0, 2.5 * float(np.median(d[inside]))))
    Q = ring_profile(L, cx, cy, R, keep & (rho >= hold), bins=128)
    first = int(math.ceil(hold * 128))
    Q[:first] = Q[first]
    res = L - sample_profile(Q, rho)
    res[~keep] = 0.0
    s = max(1, int(round(R / 90)))
    small = res[::s, ::s]
    wt = keep[::s, ::s].astype(np.float32)
    win = max(5, int(round(R * 0.28 / s)) | 1)
    # weighted mean of the remainder over a wide window (hands count for nothing)
    num = np.stack([ndi.uniform_filter(small[..., c] * wt, win) for c in range(3)], -1)
    den = ndi.uniform_filter(wt, win)[..., None]
    sm = num / np.maximum(den, 1e-3)
    sm = np.stack([ndi.gaussian_filter(sm[..., c], win / 4) for c in range(3)], -1)
    up = np.stack([np.asarray(Image.fromarray(sm[..., c].astype(np.float32), "F")
                              .resize((w, h), Image.BILINEAR)) for c in range(3)], -1)
    return sample_profile(Q, rho) + up, Q, rho, keep

# -------------------------------------------------------- the watch's dial
_ANG = np.linspace(0, 2 * np.pi, 360, endpoint=False)


def _ring(img, cx, cy, r):
    xs = (cx + r * np.cos(_ANG)).round().astype(int).clip(0, img.shape[1] - 1)
    ys = (cy + r * np.sin(_ANG)).round().astype(int).clip(0, img.shape[0] - 1)
    return img[ys, xs]


def _colour_step(a, b):
    La, Lb = a.mean(-1, keepdims=True), b.mean(-1, keepdims=True)
    ch = (a - La) - (b - Lb)
    return np.sqrt(((La - Lb)[..., 0]) ** 2 + 2 * (ch ** 2).sum(-1))


def head_from_circles(im):
    """Where there is no plain backdrop round the watch (a screenshot of a
    product page): the head is where the most edge lies on one circle, with
    other circles round the same centre (dial, rehaut, bezel). Returns a
    frame like C.head_frame, or None."""
    Wd, Hd = im.size
    s = 500 / max(Wd, Hd)
    sm = im.resize((max(1, round(Wd * s)), max(1, round(Hd * s))), Image.LANCZOS)
    g = ndi.gaussian_filter(C._lum(np.asarray(sm).astype(np.float32)), 1.2)
    gx, gy = ndi.sobel(g, 1), ndi.sobel(g, 0)
    mag = np.hypot(gx, gy)
    ys, xs = np.nonzero(mag > max(float(np.percentile(mag, 90)), 1e-3))
    ux, uy = gx[ys, xs] / mag[ys, xs], gy[ys, xs] / mag[ys, xs]
    h, w = g.shape
    radii = np.geomspace(0.05 * min(h, w), 0.48 * min(h, w), 40)
    V = []
    for r in radii:
        acc = np.zeros((h, w), np.float32)
        for sg in (1.0, -1.0):
            cx = np.round(xs + sg * r * ux).astype(int)
            cy = np.round(ys + sg * r * uy).astype(int)
            ok = (cx >= 0) & (cx < w) & (cy >= 0) & (cy < h)
            np.add.at(acc, (cy[ok], cx[ok]), 1.0)
        V.append(ndi.gaussian_filter(acc, 1.2) * 9.0 / (2 * math.pi * r))
    V = np.stack(V)                               # share of each circle on an edge
    score = np.where(V >= 0.3, V * radii[:, None, None], 0)
    best = None
    for _ in range(4):                            # the strongest few, checked for rings
        i, cy, cx = np.unravel_index(int(np.argmax(score)), score.shape)
        if score[i, cy, cx] <= 0:
            break
        col = V[:, max(0, cy - 1):cy + 2, max(0, cx - 1):cx + 2].max((1, 2))
        rings = int((col >= 0.3).sum())
        if rings >= 3 and best is None:
            best = (cx, cy, radii[i])
        score[:, max(0, cy - 4):cy + 5, max(0, cx - 4):cx + 5] = 0
    if best is None:
        return None
    cx, cy, r = best[0] / s, best[1] / s, best[2] / s
    half = 1.25 * r * 1.12
    return [round(cx - half), round(cy - half), round(cx + half), round(cy + half)]


def find_dial(im):
    """The dial of a front-on product photo: the innermost strong circle
    whose colour does not carry on past it (a printed track is a circle too,
    with dial on both sides). A dial is never the whole head: a pick past 0.9
    of the head's radius is the bezel's outer edge (a bezel the colour of the
    dial, a thin polished one), and the outermost strong edge inside 0.9 is
    the dial's. Returns ({"x","y","r"}, None) or (None, why)."""
    fr = C.head_frame(im) or head_from_circles(im)
    if not fr:
        return None, "no plain backdrop"
    x0, y0, x1, y1 = fr
    W, H = im.size
    s = 800 / max(W, H)
    sm = im.resize((round(W * s), round(H * s)), Image.LANCZOS)
    a = np.asarray(sm).astype(np.float32)
    blur = ndi.gaussian_filter(a, (1.0, 1.0, 0))
    edge = C._edge(C._lum(a), 1.0)
    cx, cy = (x0 + x1) / 2 * s, (y0 + y1) / 2 * s
    rh = (x1 - x0) / 2 * s / 1.12
    rs = np.arange(rh * 0.45, rh * 1.02, 0.5)
    prof = ndi.gaussian_filter1d(np.array([np.percentile(_ring(edge, cx, cy, r), 35) for r in rs]), 1.0)
    peaks = [i for i in range(1, len(prof) - 1)
             if prof[i] >= prof[i - 1] and prof[i] >= prof[i + 1] and prof[i] >= 0.2 * prof.max()]
    cands, seen = [], []
    for i in peaks:
        sc, x, y, r = C._snap(edge, cx, cy, float(rs[i]), search=0.03, rmin=0.985, rmax=1.015)
        if any(abs(r - q) < 1.5 for q in seen):
            continue
        seen.append(r)
        g = max(2.0, r * 0.012)
        inner = _ring(blur, x, y, r - g)
        # a little past it, at a few distances: a printed track can be two
        # lines close together with dial between them
        near = np.stack([_colour_step(inner, _ring(blur, x, y, r + k * g)) for k in (2.0, 3.0, 4.5, 6.0)])
        cands.append({"r": r, "x": x, "y": y, "same": float((near.min(0) < 26).mean()),
                      "edge": float(prof[i])})
    cands.sort(key=lambda c: c["r"])
    pick = next((c for c in cands if c["same"] < 0.5), None)
    if not pick:
        return None, "no dial edge"
    if pick["r"] > 0.9 * rh:
        top = max(c["edge"] for c in cands)
        inner = [c for c in cands if 0.6 * rh <= c["r"] <= 0.9 * rh and c["edge"] >= 0.6 * top]
        if inner:
            pick = max(inner, key=lambda c: c["r"])
    if pick["r"] > 0.92 * rh:
        return None, "fills the head"
    return {"x": pick["x"] / s, "y": pick["y"] / s, "r": pick["r"] / s}, None


def _longest_run(mask):
    """The longest run of True round a circle, as a share of it."""
    if mask.all():
        return 1.0
    m = np.roll(mask, -int(np.argmin(mask)))
    best = run = 0
    for v in m:
        run = run + 1 if v else 0
        best = max(best, run)
    return best / len(mask)


def not_round(b, rx, ry, R):
    """A dial that is not round (tank, square, crash): its own colour carries
    on past the circle with no edge in between, in whole blocks of angle.
    Returns the two shares the decision is made on."""
    edge = C._edge(C._lum(b), 1.0)
    n = 720
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
    blur = ndi.gaussian_filter(b, (1.5, 1.5, 0))

    def ring(f):
        xs, ys = rx + f * R * np.cos(ang), ry + f * R * np.sin(ang)
        return lab(np.stack([ndi.map_coordinates(blur[..., c], [ys, xs], order=1)
                               for c in range(3)], -1))

    def no_edge(f0, f1):
        fs = np.arange(f0, f1, 0.004)
        X = rx + np.outer(np.cos(ang), fs * R)
        Y = ry + np.outer(np.sin(ang), fs * R)
        E = ndi.map_coordinates(edge, [Y, X], order=1).max(1)
        return E < 0.25 * float(np.percentile(E, 75))

    inner = ring(0.95)
    wide = no_edge(0.96, 1.10)
    for f in (1.05, 1.08, 1.12):
        wide &= np.sqrt(((ring(0.94) - ring(f)) ** 2).sum(-1)) < 12
    tight = no_edge(0.975, 1.03) & (np.sqrt(((inner - ring(1.035)) ** 2).sum(-1)) < 12)
    return float(wide.mean()), _longest_run(tight)


def refine_rim(edge, cx, cy, R):
    """The visible dial edge near the found circle: on each ray the edge
    closest to it, then a circle through them, twice, narrowing."""
    n = 720
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
    for band in (0.04, 0.02, 0.012):
        rs = np.arange((1 - band) * R, (1 + band) * R, 0.25)
        X = cx + np.outer(np.cos(ang), rs)
        Y = cy + np.outer(np.sin(ang), rs)
        v = ndi.map_coordinates(edge, [Y, X], order=1, mode="nearest")
        # local peaks, the one nearest the expected radius among the strong ones
        pk = (v >= np.roll(v, 1, 1)) & (v >= np.roll(v, -1, 1))
        strong = v > 0.5 * v.max(1, keepdims=True)
        cand = pk & strong
        dist = np.abs(rs[None, :] - R)
        dist = np.where(cand, dist, np.inf)
        j = dist.argmin(1)
        okr = np.isfinite(dist[np.arange(n), j])
        ex, ey = X[np.arange(n), j], Y[np.arange(n), j]
        ok = okr.copy()
        for _ in range(4):
            x0, y0, r0 = G._circle_fit(ex[ok], ey[ok])
            res = np.abs(np.hypot(ex - x0, ey - y0) - r0)
            ok = okr & (res < max(0.8, float(np.percentile(res[okr], 60)) * 2))
        cx, cy, R = x0, y0, r0
    return cx, cy, R


def analyse_base(base):
    dial, why = find_dial(base)
    if not dial:
        return None, why
    b = np.asarray(base).astype(np.float32)
    edge = C._edge(C._lum(b), 1.0)
    rx, ry, rr = refine_rim(edge, dial["x"], dial["y"], dial["r"])
    wide, block = not_round(b, rx, ry, rr)
    if wide > 0.08 or block >= 10 / 360:
        return None, "not round"
    px_, py_, sym = G.pivot(edge, rx, ry, rr)
    return {"rim": (rx, ry, rr), "pivot": (px_, py_), "sym": sym, "found": dial}, None

# ------------------------------------------------------------ dial or part
def _k_coloured(b_lin, s_lin, s_srgb, levels=4.0):
    """Least squares b = k s + sigma (1,1,1) with a pull toward k = 1 as
    strong as the JPEG noise is large next to the dial colour. Also returns
    how far the dial colour is from grey (0 grey .. 1 pure hue)."""
    n = levels * _dlin(s_srgb)
    lam = (n * n).sum(-1)
    ss = (s_lin * s_lin).sum(-1) + lam
    s1 = s_lin.sum(-1)
    sb = (s_lin * b_lin).sum(-1) + lam
    b1 = b_lin.sum(-1)
    det = 3 * ss - s1 * s1
    k = (3 * sb - s1 * b1) / np.maximum(det, 1e-12)
    raw = (s_lin * s_lin).sum(-1)
    sep = np.clip((3 * raw - s1 * s1) / np.maximum(3 * raw, 1e-12), 0, 1)
    return np.clip(k, 0, 8.0), sep


def _date_window(part, R):
    """A bright box-shaped part (a date window: frame and white wheel) owns
    everything inside it, the black date digit too. Letters and dots are not
    boxes, so the dial seen through an O stays dial."""
    lab_, n = ndi.label(part)
    extra = np.zeros_like(part)
    if not n:
        return extra
    area_min, area_max = 0.0015 * math.pi * R * R, 0.03 * math.pi * R * R
    for i, sl in enumerate(ndi.find_objects(lab_), start=1):
        comp = lab_[sl] == i
        filled = ndi.binary_fill_holes(comp)
        a = float(filled.sum())
        hgt, wid = comp.shape
        if not (area_min <= a <= area_max) or not (0.5 <= wid / max(hgt, 1) <= 2.2):
            continue
        if a / float(hgt * wid) < 0.8:
            continue
        extra[sl] |= filled & ~comp
    return extra


def _k_neutral(b_lin, s_lin, R, part_ratio=14.0, grow_ratio=8.0):
    """Black or grey dial: parts by brightness, edges unmixed."""
    lb = b_lin @ LUM
    ls = np.maximum(s_lin @ LUM, 1e-5)
    r = lb / ls
    part = r >= part_ratio
    part = ndi.binary_opening(part, iterations=1) | (r >= 3 * part_ratio)
    # a steel facet turned away from the light can be only ~10x the dial,
    # near what the brightest ridge of the dial's pattern reaches; it always
    # touches the bright steel, so grow the parts into it
    part = ndi.binary_propagation(part, mask=part | (r >= grow_ratio))
    part = part | _date_window(part, R)
    lp = ndi.grey_dilation(np.where(part, lb, 0), size=5)
    band = ndi.binary_dilation(part, iterations=2) & ~part
    cov = np.zeros_like(lb)
    cov[part] = 1.0
    cb = (lb - ls) / np.maximum(lp - ls, 1e-5)
    cov[band] = np.clip(cb[band], 0, 1)
    k = (1 - cov) * np.minimum(r, 1.0)
    # right next to a part a darker pixel is JPEG ringing, not a shadow
    ring1 = ndi.binary_dilation(part, iterations=1) & ~part
    k[ring1] = 1 - cov[ring1]
    return k, cov


def dial_share(b, R, ccx, ccy):
    """Per-pixel dial share k (how much of the pixel is dial), as in the recolour."""
    h, w = b.shape[:2]
    yy, xx = np.mgrid[:h, :w]
    rho = np.hypot(xx - ccx, yy - ccy) / R
    inside = rho < 1.0
    Lb = lab(b)
    Ls, Q, _, _ = plain_surface(Lb, inside, R, ccx, ccy)
    s_srgb = rgb(Ls)
    s_old = to_lin(s_srgb)
    b_lin = to_lin(b)
    kc, sep = _k_coloured(b_lin, s_old, s_srgb)
    kn, cov_n = _k_neutral(b_lin, s_old, R)
    wc = np.clip((sep - 0.06) / 0.12, 0, 1)
    near_part = ndi.binary_dilation(cov_n > 0.02, iterations=2)
    k = wc * np.where(near_part, np.minimum(kc, kn), kc) + (1 - wc) * kn
    rest = np.maximum(b_lin - kc[..., None] * s_old, 0) @ LUM
    no_colour = np.clip(rest / np.maximum(b_lin @ LUM, 1e-5), 0, 1)
    dL = Lb[..., 0] - Ls[..., 0]
    cov_dark = wc * no_colour * np.clip((-dL - 15) / 15, 0, 1)
    ratio = (b_lin @ LUM) / np.maximum(s_old @ LUM, 1e-5)
    cov_k = wc * np.clip((0.5 - kc) / 0.4, 0, 1) * np.clip((ratio - 0.8) / 0.4, 0, 1)
    cov = np.maximum(np.maximum(cov_n, cov_dark), cov_k)
    return {"rho": rho, "inside": inside, "Lb": Lb, "Ls": Ls, "Q": Q, "s_old": s_old,
            "b_lin": b_lin, "k": k, "kn": kn, "cov": cov, "wc": wc, "D": _de(Lb, Ls)}

# ---------------------------------------------------------- the loose dial
def clean_foreign(px, R):
    """Anything foreign lying over the dial from outside it (a pen line drawn
    on the photo, a neighbouring dial): vivid, not the dial's colour, and
    touching the rim. Filled with the same dial turned by whole hours, which
    carries its own texture, dots and light. Returns (pixels, count)."""
    n = px.shape[0]
    c = (n - 1) / 2
    yy, xx = np.mgrid[:n, :n]
    rho = np.hypot(xx - c, yy - c) / R
    ring = np.clip((rho * 60).astype(int), 0, 66)
    med = np.zeros((67, 3), np.float32)
    for i in range(67):
        sel = px[ring == i]
        med[i] = np.median(sel, axis=0) if len(sel) else 0
    base = med[ring]
    diff = np.sqrt(((px - base) ** 2).sum(-1))
    mx, mn = px.max(-1), px.min(-1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1), 0)
    bmx, bmn = base.max(-1), base.min(-1)
    bsat = np.where(bmx > 0, (bmx - bmn) / np.maximum(bmx, 1), 0)
    dh = np.abs(C._hue(px) - C._hue(base))
    dh = np.minimum(dh, 360 - dh)
    odd = ((diff > 60) & (sat > 0.4) & (mx > 140) & (rho <= 1.0)
           & ((dh > 40) | (bsat < 0.25) | (bmx < 70)))
    odd = ndi.binary_dilation(odd, iterations=max(2, int(R / 60)))
    lab_, k = ndi.label(odd)
    keep = np.zeros_like(odd)
    for i in range(1, k + 1):
        comp = lab_ == i
        if (comp & (rho > 0.88)).sum() > 8 and comp.sum() < 0.12 * n * n:
            keep |= comp
    keep &= rho <= 1.0
    if not keep.any():
        return px, 0
    ky, kx = np.nonzero(keep)
    best = None
    for kk in (1, -1, 2, -2, 3, -3):
        a = math.radians(30 * kk)
        sx = c + (kx - c) * math.cos(a) - (ky - c) * math.sin(a)
        sy = c + (kx - c) * math.sin(a) + (ky - c) * math.cos(a)
        bad = ndi.map_coordinates(keep.astype(np.float32), [sy, sx], order=0).mean()
        if best is None or bad < best[0]:
            best = (bad, sx, sy)
    _, sx, sy = best
    out = px.copy()
    for ch in range(3):
        out[ky, kx, ch] = ndi.map_coordinates(px[..., ch], [sy, sx], order=1)
    soft = ndi.gaussian_filter(keep.astype(np.float32), 1.5)
    soft = np.maximum(soft, keep.astype(np.float32))[..., None]
    return px * (1 - soft) + out * soft, int(keep.sum())


def prepare_loose(sheet_arr, circle):
    rec = G.rectify(sheet_arr, circle)
    if rec is None:
        return None
    px, R = rec["px"].astype(np.float32), rec["R"]
    n = px.shape[0]
    c = (n - 1) / 2
    yy, xx = np.mgrid[:n, :n]
    rho = np.hypot(xx - c, yy - c) / R
    px, foreign = clean_foreign(px, R)
    La = lab(px)
    op = G.find_opening(La, rho, R)
    turn, strength = G.turn_of(px, R, op)
    # the centre hole shows the table: fill it from just outside, along each ray
    ringv = np.median(La[(rho > 0.11) & (rho < 0.16)], axis=0)
    D = _de(La, ringv)
    hole = (rho < 0.1) & (D > 16)
    lab_, k = ndi.label(hole)
    ci = lab_[int(round(c)), int(round(c))]
    if ci:
        hole = lab_ == ci
    else:
        hole = rho < 0.03
    hole = ndi.binary_dilation(ndi.binary_fill_holes(hole), iterations=2)
    rh = float(rho[hole].max()) * R if hole.any() else 0.0
    if hole.any():
        hy, hx = np.nonzero(hole)
        ang = np.arctan2(hy - c, hx - c)
        for ch in range(3):
            # median of a short stretch just outside the hole on that ray
            vals = [ndi.map_coordinates(px[..., ch], [c + (rh + dr) * np.sin(ang), c + (rh + dr) * np.cos(ang)], order=1)
                    for dr in (1.5, 3.0, 4.5)]
            px[hy, hx, ch] = np.median(vals, axis=0)
        sm = ndi.gaussian_filter(px, (1.0, 1.0, 0))
        px = np.where(hole[..., None], sm, px)
    # the face's outermost ring holds the dial's bevel and the table behind
    # it, blurred together: carry the ring just inside it outward instead
    edge_r = 0.975
    out_ring = rho > edge_r
    if out_ring.any():
        oy, ox = np.nonzero(out_ring)
        ang = np.arctan2(oy - c, ox - c)
        for ch in range(3):
            px[oy, ox, ch] = ndi.map_coordinates(px[..., ch], [c + edge_r * R * np.sin(ang), c + edge_r * R * np.cos(ang)], order=1)
    opening = None
    if op is not None:
        opening = ndi.binary_dilation(op["mask"], iterations=1)
    return {"px": px, "R": R, "c": c, "turn": turn, "turn_strength": strength, "foreign_px": foreign,
            "opening": opening, "rect": {k: v for k, v in rec.items() if k != "px"},
            "hole_r": round(rh / R, 3)}


def _solid_edge(al, c, R, n=720, start=1.05):
    """How far the cutout's face reaches on each ray from c, in px: where its
    transparency starts, a little inside, smoothed round the circle."""
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
    rs = np.arange(start * R, 1.6 * R, 0.5)
    X = c + np.outer(np.cos(ang), rs)
    Y = c - np.outer(np.sin(ang), rs)
    v = ndi.map_coordinates(al, [Y, X], order=1, cval=0.0)
    off = v < 0.95
    first = np.where(off.any(1), off.argmax(1), len(rs) - 1)
    edge = rs[first] - 1.5
    # a median round the circle: a chip or a stray pixel on one ray is not the edge
    edge = ndi.median_filter(edge, size=9, mode="wrap")
    return ang, edge


def prepare_cutout(path, target_r):
    """A premium cutout (a dial shot square-on, cut out on a transparent
    backdrop) as a loose dial whose minute-dot track is target_r px across
    from its centre. The track is the yardstick rather than the cutout's
    outline: the outlines of the 9 Dec cutouts differ in size (track 443 to
    504 px) and some are squashed a little (Navy 2.9%), and their centre
    holes sit 4 to 6 px off the track's centre. So the track's ellipse is
    found, made a circle of radius target_r, and everything else follows it.
    Shrinking happens once, with a proper filter, so fine guilloché does not
    shimmer. Returns the same dict as prepare_loose, or None."""
    src = Image.open(path)
    im = ImageOps.exif_transpose(src).convert("RGBA")
    a = np.asarray(im).astype(np.float32)
    al = a[..., 3] / 255.0
    rgb_ = np.asarray(C._to_srgb(src, im.convert("RGB"))).astype(np.float32)
    disc = ndi.binary_fill_holes(al > 0.5)
    if disc.sum() < 2000:
        return None
    ys, xs = np.nonzero(disc)
    cx, cy = float(xs.mean()), float(ys.mean())
    Ra = math.sqrt(disc.sum() / math.pi)
    g = C._lum(rgb_)
    best = None
    for px_, py_ in G._track_points(g, cx, cy, Ra):
        res = G.ransac_ellipse(px_, py_, 0.7 * Ra, 1.0 * Ra, tol=0.006, iters=1500)
        if res and (best is None or res[1] > best[1]):
            best = res
    if best is None or best[1] < CUTOUT_MIN_DOTS:
        return None
    x0, y0, A, B, th = best[0]
    Rt = math.sqrt(A * B)

    # the date window: on a cutout whose window was cut out too, the hole
    # itself (taken before any filling); else found by its frame below
    win = None
    holes = disc & (al < 0.5)
    lab_, k = ndi.label(holes)
    for i, sl in enumerate(ndi.find_objects(lab_), start=1):
        comp = lab_[sl] == i
        area = float(comp.sum())
        hy, hx = ndi.center_of_mass(comp)
        r = math.hypot(hx + sl[1].start - x0, hy + sl[0].start - y0) / Rt
        if 0.5 <= r <= 0.95 and 0.003 * math.pi * Rt * Rt <= area <= 0.03 * math.pi * Rt * Rt:
            win = lab_ == i

    # see-through pixels (outside the face, the centre hole, the window) take
    # the colour of the nearest solid pixel: nothing from the backdrop
    solid = al > 0.95
    if not solid.all():
        _, (iy, ix) = ndi.distance_transform_edt(~solid, return_indices=True)
        rgb_ = rgb_[iy, ix]
    # the centre hole and the thin dark bevel round it take the dial just
    # outside them, ray by ray (the watch's own cap sits over the middle):
    # filled from the nearest pixel they would show as a dark disc
    cen = holes & (np.hypot(np.arange(a.shape[1])[None, :] - x0, np.arange(a.shape[0])[:, None] - y0) < 0.2 * Rt)
    lab_c, kc = ndi.label(cen)
    if kc:
        sizes = ndi.sum(cen, lab_c, range(1, kc + 1))
        big = lab_c == 1 + int(np.argmax(sizes))
        hcy, hcx = ndi.center_of_mass(big)
        rim = math.sqrt(big.sum() / math.pi) + max(4.0, 0.01 * Rt)
        reg = np.hypot(np.arange(a.shape[1])[None, :] - hcx, np.arange(a.shape[0])[:, None] - hcy) < rim
        ry_, rx_ = np.nonzero(reg)
        ang = np.arctan2(ry_ - hcy, rx_ - hcx)
        for ch in range(3):
            vals = [ndi.map_coordinates(rgb_[..., ch], [hcy + (rim + dr) * np.sin(ang), hcx + (rim + dr) * np.cos(ang)], order=1)
                    for dr in (2.0, 5.0, 8.0, 11.0)]
            rgb_[ry_, rx_, ch] = np.median(vals, axis=0)
        sm = ndi.gaussian_filter(rgb_, (2.0, 2.0, 0))
        rgb_ = np.where(ndi.binary_dilation(reg, iterations=2)[..., None], sm, rgb_)

    # shrink once, filtered, to about the size needed
    f = min(1.0, target_r / Rt)
    if f < 1.0:
        Hs, Ws = rgb_.shape[:2]
        size = (max(1, round(Ws * f)), max(1, round(Hs * f)))
        small = Image.fromarray(rgb_.clip(0, 255).round().astype(np.uint8)).resize(size, Image.LANCZOS)
        rgb_ = np.asarray(small).astype(np.float32)
        fx_, fy_ = size[0] / Ws, size[1] / Hs
        al = np.asarray(Image.fromarray((al * 255).round().astype(np.uint8)).resize(size, Image.BILINEAR)).astype(np.float32) / 255.0
        if win is not None:
            win = np.asarray(Image.fromarray(win.astype(np.uint8) * 255).resize(size, Image.BILINEAR)) > 127
    else:
        fx_ = fy_ = 1.0

    # the track's ellipse made a circle of radius target_r round c
    n = 2 * int(math.ceil(1.32 * target_r)) + 1
    c = (n - 1) / 2
    yy, xx = np.mgrid[:n, :n].astype(np.float64)
    u, v = (xx - c) / target_r, (yy - c) / target_r
    ct, st = math.cos(th), math.sin(th)
    up, vp = u * ct + v * st, -u * st + v * ct
    sx = (x0 + A * up * ct - B * vp * st + 0.5) * fx_ - 0.5
    sy = (y0 + A * up * st + B * vp * ct + 0.5) * fy_ - 0.5
    px = np.stack([ndi.map_coordinates(rgb_[..., ch], [sy, sx], order=3, mode="nearest")
                   for ch in range(3)], -1).clip(0, 255)
    alc = ndi.map_coordinates(al, [sy, sx], order=1, cval=0.0)

    # past the face's edge (only seen where the watch's opening sits off the
    # pivot): the face mirrored back across its edge, so its grain carries on
    ang_e, edge = _solid_edge(alc, c, target_r)
    rr_ = np.hypot(xx - c, yy - c)
    th_ = np.mod(np.arctan2(-(yy - c), xx - c), 2 * np.pi)
    E = np.interp(th_, np.r_[ang_e, 2 * np.pi], np.r_[edge, edge[0]])
    out = rr_ > E
    if out.any():
        rm = np.maximum(2 * E[out] - rr_[out], 0.5 * E[out])
        mx = c + rm * np.cos(th_[out])
        my = c - rm * np.sin(th_[out])
        for ch in range(3):
            px[..., ch][out] = ndi.map_coordinates(px[..., ch], [my, mx], order=1)

    opening = None
    if win is not None:
        opening = ndi.map_coordinates(win.astype(np.float32), [sy, sx], order=1) > 0.5
    else:
        rho = rr_ / target_r
        op = G.find_opening(lab(px), rho * 0.9, target_r / 0.9)
        if op is not None:
            opening = op["mask"]
    if opening is not None:
        opening = ndi.binary_dilation(opening, iterations=1)
    op_ang = None
    if opening is not None:
        oy, ox = np.nonzero(opening)
        op_ang = {"ang": math.degrees(math.atan2(-(oy.mean() - c), ox.mean() - c))}
    turn, strength = G.turn_of(px, target_r, op_ang)
    # a cutout is square to the page: a reading far off upright is a misread
    if abs(turn) > CUTOUT_MAX_TURN:
        turn = 0.0
    return {"px": px, "R": float(target_r), "c": c, "turn": turn, "turn_strength": strength,
            "foreign_px": 0, "opening": opening,
            "rect": {"how": "cutout", "track_px": round(Rt, 1),
                     "squash": round(max(A, B) / min(A, B), 4), "dots": int(best[1]),
                     "shrunk": round(f, 3)},
            "hole_r": 0.0}


# --------------------------------------------------------------- the hands
def _across(pol, rs, dth):
    """pol[theta, r]: the length in pixels of the run along the circle (at
    that radius) each True cell is in; 0 elsewhere."""
    out = np.zeros(pol.shape, np.float32)
    n = pol.shape[0]
    for shift in (0, n // 2):
        p = np.roll(pol, shift, 0)
        lab_, k = ndi.label(p, structure=np.array([[0, 1, 0], [0, 1, 0], [0, 1, 0]], bool))
        if not k:
            continue
        size = np.bincount(lab_.ravel())
        size[0] = 0
        px = size[lab_] * rs[None, :] * dth
        out = np.maximum(out, np.roll(px, -shift, 0))
    return out * pol


def _widen(pol, rs, dth, side):
    """pol[theta, r] grown along theta by side px at each radius."""
    out = pol.copy()
    k = np.minimum(np.ceil(side / np.maximum(rs * dth, 1e-9)), pol.shape[0] // 8).astype(int)
    for kk in np.unique(k):
        cols = np.nonzero(k == kk)[0]
        if kk > 0:
            out[:, cols] = ndi.maximum_filter1d(pol[:, cols].astype(np.uint8), 2 * kk + 1,
                                                axis=0, mode="wrap") > 0
    return out


def reach_mask(S, ccx, ccy, R, start_max=0.1, gap=None):
    """The hands, from S (what stands out) joined to the pivot along each
    ray: a run that starts within start_max R of the pivot (or, for a hand
    whose root by the cap is dark, a long narrow run starting a little
    further out), read with each ray seeing SIDE px to each side and small
    breaks bridged. Everything on a reached ray up to its reach is hand, up
    to the first wide print the ray runs into. Inside 0.62 R also what is
    joined to such runs through parts that run outward (the sides of a
    Mercedes ring), and a hand's head (_tips). Short blobs (letters a hand
    passes over) are dropped.
    Returns (mask, the part of it that is hand through and through, how far
    the longest hand reaches in R)."""
    gap = gap or max(2.0, R * 0.008)
    step = 0.5
    nth = int(math.ceil(2 * math.pi * R * 1.5))
    th = np.linspace(0, 2 * np.pi, nth, endpoint=False)
    rs = np.arange(0, R * 0.99, step)
    X = ccx + np.outer(np.cos(th), rs)
    Y = ccy + np.outer(np.sin(th), rs)
    pol = ndi.map_coordinates(S.astype(np.float32), [Y, X], order=1) > 0.5
    cap_n = int(0.07 * R / step)
    run = max(3, int(0.11 * R / step))
    g = int(round(gap / step))
    # a ray sees what lies within SIDE px of it, and a break of up to the gap
    # along it is bridged: a polished hand's highlights and a thin hand a
    # pixel off the pivot no longer cut it into pieces too short to count
    seen = _widen(pol, rs, 2 * math.pi / nth, SIDE)
    seen = ndi.binary_closing(seen, structure=np.ones((1, g + 1), bool)) | seen
    opened = ndi.binary_opening(seen, structure=np.ones((1, run), bool))
    opened[:, :cap_n] |= pol[:, :cap_n]
    # what may be joined to a hand is judged on the ray alone, as before:
    # print beside a hand is not made part of it by the widening
    opened1 = ndi.binary_opening(pol, structure=np.ones((1, run), bool))
    opened1[:, :cap_n] |= pol[:, :cap_n]
    # Print a hand runs over (a block of text lines, a line of the logo) is
    # wide across the ray; a hand is narrow, a Mercedes ring at most WIDE_MAX R
    # across. A ray may run on through wide print but is only reached as far
    # as the narrow part it comes out into; wide print is never joined.
    across = _across(pol, rs, 2 * math.pi / nth)
    wide = (across > WIDE_MAX * R) & (rs[None, :] > 0.1 * R)
    narrow = opened & ~wide
    narrow1 = opened1 & ~wide
    cont = opened | wide
    smax = int(start_max * R / step)
    # a hand whose root by the cap is dark (polished, in the cap's shadow)
    # shows only from further out: a long narrow run starting within FAR_START
    # R counts too, and the root between it and the cap goes with it
    far, lmin = int(FAR_START * R / step), int(FAR_LEN * R / step)
    reach = np.zeros(nth)          # from runs that start at the cap
    reach_far = np.zeros(nth)      # from a long narrow run starting a little out
    far_at = np.zeros(nth)
    for i in range(nth):
        idx = np.nonzero(cont[i])[0]
        if not len(idx) or idx[0] > smax:
            continue
        brk = np.nonzero(np.diff(idx) > g)[0]
        starts = np.r_[idx[0], idx[brk + 1]]
        ends = np.r_[idx[brk], idx[-1]]
        j = int(np.nonzero(starts <= smax)[0].max())
        a0, a1 = starts[0], ends[j] + 1
        on = np.nonzero(narrow[i, a0:a1])[0]
        if len(on):
            reach[i] = rs[a0 + on[-1]]
        for k in np.nonzero((starts > smax) & (starts <= far))[0]:
            if k > j and narrow[i, starts[k]:ends[k] + 1].sum() >= lmin:
                on = np.nonzero(narrow[i, starts[k]:ends[k] + 1])[0]
                reach_far[i] = max(reach[i], rs[starts[k] + on[-1]])
                far_at[i] = rs[starts[k]]
    # a dark-rooted hand is one narrow band of such rays, alone (many bands
    # close together are a window onto the movement, or a subdial) and clear
    # of wide print: a run along the edge of a subdial or a window has it
    # beside it for a good part of its way (26's lower subdial: half)
    bands = []
    for ii in _bands(reach_far > reach):
        width = len(ii) * (2 * math.pi / nth) * float(np.median(far_at[ii]))
        bands.append((ii, _mean_angle(ii, nth), width))
    for k, (ii, ang, width) in enumerate(bands):
        close = any(abs(math.remainder(ang - other, 2 * math.pi)) < math.radians(12)
                    for m, (_, other, _) in enumerate(bands) if m != k)
        seg = (rs >= float(np.median(far_at[ii]))) & (rs <= float(reach_far[ii].max()))
        clear = bool(seg.any()) and float(wide[ii][:, seg].any(0).mean()) < 0.1
        if width <= FAR_WIDTH * R and not close and clear:
            reach[ii] = reach_far[ii]
    h, w = S.shape
    yy, xx = np.mgrid[:h, :w]
    r = np.hypot(xx - ccx, yy - ccy)
    a = np.mod(np.arctan2(yy - ccy, xx - ccx), 2 * np.pi)
    ai = np.round(a / (2 * np.pi) * nth).astype(int) % nth
    reach_s = np.maximum(np.maximum(reach, np.roll(reach, 1)), np.roll(reach, -1))
    # everything on a reached ray up to its reach is hand (the inside of an
    # outlined hand looks like the dial, and a dark root by the cap is no
    # part), up to where the ray first runs into wide print: beyond that only
    # what stands out goes with the hand, so the dial between letters a hand
    # runs over is not kept
    ri = np.clip(np.round(r / step).astype(int), 0, len(rs) - 1)
    wide_at = np.where(wide.any(1), rs[np.argmax(wide, axis=1)], np.inf)
    wide_s = np.minimum(np.minimum(wide_at, np.roll(wide_at, 1)), np.roll(wide_at, -1))
    star = (r <= np.minimum(reach_s, wide_s)[ai]) & (reach_s[ai] > 0)
    by_ray = star | ((r <= reach_s[ai]) & S)
    run_ok = narrow1[ai, ri] & S & (r < 0.62 * R)
    lab_, n = ndi.label(run_ok | by_ray, structure=np.ones((3, 3), bool))
    ids = np.unique(lab_[by_ray & (r < start_max * R)])
    ids = ids[ids > 0]
    joined = np.isin(lab_, ids) & (run_ok | by_ray)
    tips = _tips(S, by_ray | joined, reach_s, nth, ccx, ccy, R, xx, yy)
    return by_ray | joined | tips, star | tips, float(reach.max()) / R


def _bands(on):
    """Runs of True in a circular array, as index arrays (a run across the
    end and the start is one run)."""
    n = len(on)
    if on.all():
        return [np.arange(n)]
    lab, k = ndi.label(np.r_[on, on])
    out = []
    for i in range(1, k + 1):
        ii = np.nonzero(lab == i)[0]
        # each run once: not the second copy, nor the tail of one that wraps
        if ii[0] >= n or (ii[0] == 0 and on[-1]):
            continue
        out.append(ii % n)
    return out


def _mean_angle(ii, n, w=None):
    return float(np.angle(np.sum((1 if w is None else w) * np.exp(1j * ii * 2 * np.pi / n))))


def _tips(S, hand, reach, nth, ccx, ccy, R, xx, yy):
    """The head of a hand that is wider than a hand may be (a snowflake's
    square, an arrow, a lollipop): a solid shape touching the end of a hand
    and centred on its line. A word or numeral beside a hand's tip is off
    its line, and stays dial."""
    out = np.zeros_like(S)
    hands = _bands(reach > 0.25 * R)
    if not hands:
        return out
    # a head drawn as an outline (a snowflake's square) is the hole inside
    # that outline; one drawn solid is a piece of S of its own
    holes = ndi.binary_fill_holes(S) & ~S & ~hand
    pieces, npc = ndi.label(S & ~hand, structure=np.ones((3, 3), bool))
    hl, nh = ndi.label(holes)
    pieces = np.where(hl > 0, hl + npc, pieces)
    if not npc + nh:
        return out
    near = ndi.binary_dilation(hand, iterations=2)
    hys, hxs = np.nonzero(hand)
    grow = max(3, int(round(R / 60)))       # an outline's width, about
    for ii in hands:
        rt = float(reach[ii].max())
        ang = _mean_angle(ii, nth, reach[ii])
        ux, uy = math.cos(ang), math.sin(ang)
        tx, ty = ccx + rt * ux, ccy + rt * uy
        box = np.hypot(xx - tx, yy - ty) < 0.06 * R
        # the shaft just before the tip: a head is wider than it
        h_al = (hxs - ccx) * ux + (hys - ccy) * uy
        h_sd = -(hxs - ccx) * uy + (hys - ccy) * ux
        sh = (h_al > rt - 0.1 * R) & (h_al < rt - 0.03 * R) & (np.abs(h_sd) < 0.1 * R)
        shaft = float(h_sd[sh].max() - h_sd[sh].min() + 1) if sh.sum() > 3 else 0.0
        for pid in np.unique(pieces[box & (pieces > 0)]):
            comp = pieces == pid
            # it touches the hand: a solid head directly, an outlined one
            # (a hole) through its outline
            touch = ndi.binary_dilation(comp, iterations=grow) if pid > npc else comp
            if not (touch & near).any():
                continue
            ys, xs = np.nonzero(comp)
            along = (xs - ccx) * ux + (ys - ccy) * uy        # along the hand's line
            side = -(xs - ccx) * uy + (ys - ccy) * ux        # across it
            wide_ = side.max() - side.min() + 1
            if len(ys) > TIP_AREA * math.pi * R * R:
                continue
            if along.max() - along.min() > TIP_SIZE * R or wide_ > TIP_SIZE * R:
                continue
            if along.min() < rt - TIP_SIZE * R or abs(side.mean()) > 0.2 * wide_ + 2:
                continue
            if wide_ < 1.3 * shaft or along.max() - along.min() < 0.03 * R:
                continue
            # and mirror-symmetric about the hand's line, as every head is
            # (a numeral the hand points at is not: "10")
            fy, fx = np.nonzero(ndi.binary_fill_holes(comp))
            fa = np.round((fx - ccx) * ux + (fy - ccy) * uy).astype(int)
            fs = np.round(-(fx - ccx) * uy + (fy - ccy) * ux).astype(int)
            own = set(zip(fa.tolist(), fs.tolist()))
            mir = set(zip(fa.tolist(), (-fs).tolist()))
            if len(own & mir) < 0.6 * len(own | mir):
                continue
            head = ndi.binary_fill_holes(comp)
            # with its outline
            out |= head | (ndi.binary_dilation(head, iterations=max(2, int(round(R / 120)))) & S)
    return out


def find_hands(b, M, part, inside, ccx, ccy, R):
    """Returns (H, solid, info): H is everything that is hand or cap (the band
    the watch keeps), solid is the part of it kept exactly as it is."""
    g = C._lum(b)
    gs = ndi.gaussian_filter(g, 1.0)
    Gm = np.hypot(ndi.sobel(gs, 1), ndi.sobel(gs, 0)) / 8
    rho = M["rho"]
    dial_px = inside & (rho > 0.2) & (rho < 0.9)
    tD = max(14.0, 3.0 * float(np.median(M["D"][dial_px])))
    tG = max(9.0, 3.0 * float(np.percentile(Gm[dial_px], 75)))
    strong = (M["cov"] > 0.5) | (M["D"] > 2.2 * tD)
    Q = ((Gm > tG) | strong) & inside
    h, w = Q.shape
    yy, xx = np.mgrid[:h, :w]
    r = np.hypot(xx - ccx, yy - ccy)
    # the inside of an outlined hand: a hole in the outline that runs along
    # the ray (long and narrow), and the hole around the pivot (the cap).
    # Round holes (letters, the ring of a Mercedes hand, a date window) stay
    # dial. An outline with a pixel missing (a highlight, the tip) still closes.
    Qc = Q | ndi.binary_closing(Q, structure=G._disk(max(1, int(round(R / 150)))))
    holes = ndi.binary_fill_holes(Qc) & ~Q
    # the cap's inside and the insides of the hands it holds are one hole when
    # the cap's ring is open where a hand leaves it: cut them apart there
    cut = holes & ~((r > 0.06 * R - 0.75) & (r < 0.06 * R + 0.75))
    lab_, n = ndi.label(cut)
    fill = np.zeros_like(holes)
    cid = lab_[int(round(ccy)), int(round(ccx))]
    for i, sl in enumerate(ndi.find_objects(lab_), start=1):
        comp = lab_[sl] == i
        rr_ = r[sl][comp]
        if i == cid:
            # the cap: a round hole about the pivot, not a wedge between two hands
            if rr_.max() < 0.1 * R and comp.sum() >= 0.5 * math.pi * rr_.max() ** 2:
                fill[sl] |= comp
            continue
        area = comp.sum()
        if area < 6 or area > 0.012 * math.pi * R * R:
            continue
        Lr = rr_.max() - rr_.min() + 1
        if Lr >= 0.05 * R and Lr >= 2.5 * area / Lr and rr_.min() < 0.5 * R:
            # seen from the pivot a hand's inside is a sliver: at its outer end
            # at most 0.15 rad across on the store photos (a skeleton minute
            # hand). The gap between two hands closed off by a line of print
            # beyond them spans the angle between them (0.28 and 0.5 rad on a
            # 554 px upload), and stays dial.
            if rr_.max() > 0.25 * R and _outer_spread(comp, sl, rr_, Lr, ccx, ccy) > HOLLOW_SPREAD:
                continue
            fill[sl] |= comp
    ring = holes & ~cut
    fill |= ring & ndi.binary_dilation(fill, iterations=2)
    S = Q | fill
    H, star, longest = reach_mask(S, ccx, ccy, R)
    # the cap itself: on the store photos it reaches 0.065 to 0.073 R from the
    # pivot, so this much is always cap; a polished one can look like the dial
    capd = r < 0.04 * R
    H |= capd
    # kept exactly as it is: the hand's own pixels (they stand out from the
    # dial, or lie inside its outline); a gap between letters a hand runs
    # over is dial, and goes with the old dial
    solid = ndi.binary_erosion(H, iterations=max(1, int(round(R / 250))))
    solid &= ndi.binary_dilation(part, iterations=1) | fill
    solid |= (fill & (r < 0.1 * R) & H) | capd
    solid |= ndi.binary_erosion(star, iterations=max(1, int(round(R / 200)))) & H
    info = {"filled_px": int((H & fill).sum()), "longest": round(longest, 3)}
    return H, solid, info


def _outer_spread(comp, sl, rr_, Lr, ccx, ccy):
    """How wide a hole is across, seen from the pivot, at its outer end (the
    quarter of its length furthest out), in radians. rr_ is the distance of
    each of its pixels from the pivot, in np.nonzero order."""
    ys, xs = np.nonzero(comp)
    th = np.arctan2(ys + sl[0].start - ccy, xs + sl[1].start - ccx)
    outer = rr_ >= rr_.max() - 0.25 * Lr
    t0 = np.angle(np.mean(np.exp(1j * th[outer])))
    return float(np.ptp(np.angle(np.exp(1j * (th[outer] - t0)))))


def _edge_k(M, near, R):
    """On a black, grey or white dial, how much of each pixel is dial: by its
    brightness between the dial's and that of the part beside it (in `near`,
    the brightest or darkest within reach). A shadow, darker than the dial
    with no dark part beside it, counts as dial at its own darkness."""
    band = max(2, int(R / 120))
    lb = M["b_lin"] @ LUM
    ls = np.maximum(M["s_old"] @ LUM, 1e-5)
    hi = ndi.grey_dilation(np.where(near, lb, 0.0), size=2 * band + 3)
    lo = ndi.grey_erosion(np.where(near, lb, 9.0), size=2 * band + 3)
    up = np.clip((lb - ls) / np.maximum(hi - ls, 1e-5), 0, 1) * (hi > 1.5 * ls)
    dn = np.clip((ls - lb) / np.maximum(ls - lo, 1e-5), 0, 1) * (lo < ls / 1.5)
    return np.where(dn > 0, 1 - dn, (1 - up) * np.minimum(lb / ls, 1.0))


def _matte(b_lin, s_old, fg, part, R):
    """The edge of a kept part (a hand, the logo) unmixed against its own
    colour just inside it and the old dial's own colour just outside it:
    b = (1 - k) F + k B. Next to a dark facet F is dark too, so the facet is
    not mistaken for dial; next to a bright one the old dial's dark rim round
    it comes out. Returns k, where it could be read, and B."""
    core = ndi.binary_erosion(fg, iterations=1)
    band = ndi.binary_dilation(fg, iterations=2) & ~core
    sig = max(1.0, R / 250)

    def local_mean(mask, sigma):
        w = ndi.gaussian_filter(mask.astype(np.float32), sigma)
        m = np.stack([ndi.gaussian_filter(b_lin[..., ch] * mask, sigma) for ch in range(3)], -1)
        return m / np.maximum(w, 1e-6)[..., None], w

    F, wF = local_mean(core, sig)
    plain = ~ndi.binary_dilation(fg | part, iterations=2)
    B, wB = local_mean(plain, 2 * sig)
    B = np.where((wB > 0.05)[..., None], B, s_old)
    d = F - B
    dd = (d * d).sum(-1)
    k = np.clip(((F - b_lin) * d).sum(-1) / np.maximum(dd, 1e-9), 0, 1)
    # readable only where the part and the dial differ well past JPEG noise
    ok = band & (wF > 0.05) & (np.sqrt(dd) > 0.04 + 0.25 * np.sqrt((B * B).sum(-1)))
    return k, ok, B


# ----------------------------------------------------------- date and logo
def _wheel_patch(src, tw, th_):
    """The date wheel scaled into a tw x th_ opening, keeping its proportions."""
    sh, sw = src.shape[:2]
    want = tw / max(th_, 1)
    if sw / max(sh, 1) > want:
        nw = max(1, int(round(sh * want)))
        src = src[:, (sw - nw) // 2:(sw - nw) // 2 + nw]
    else:
        nh = max(1, int(round(sw / want)))
        src = src[(sh - nh) // 2:(sh - nh) // 2 + nh]
    return np.asarray(Image.fromarray(src.clip(0, 255).astype(np.uint8))
                      .resize((tw, th_), Image.LANCZOS)).astype(np.float32)


def _drawn_wheel(tw, th_):
    """A plain white date wheel with a date on it, for a watch whose own wheel
    could not be read: a regular-weight digit about two thirds the window's
    height, as on a real wheel."""
    big = 8
    W_, H_ = tw * big, th_ * big
    im = Image.new("RGB", (W_, H_), (238, 236, 230))
    text = "8"
    path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
    try:
        probe = ImageFont.truetype(path, 100)
        b0 = ImageDraw.Draw(im).textbbox((0, 0), text, font=probe)
        size = max(4, int(100 * 0.64 * H_ / max(1, b0[3] - b0[1])))
        font = ImageFont.truetype(path, size)
    except Exception:
        font = ImageFont.load_default()
    d = ImageDraw.Draw(im)
    box = d.textbbox((0, 0), text, font=font)
    d.text(((W_ - (box[2] - box[0])) / 2 - box[0], (H_ - (box[3] - box[1])) / 2 - box[1]),
           text, fill=(30, 30, 32), font=font)
    return np.asarray(im.resize((tw, th_), Image.LANCZOS)).astype(np.float32)


def _base_turn(b, pcx, pcy, R, hands):
    """How far the watch's hour marks are turned from upright, from the
    12-fold pattern of its marker ring (hands left out). 0 when weak."""
    g = C._lum(b)
    th = np.linspace(0, 2 * np.pi, 1440, endpoint=False)
    vals, wts = [], []
    hm = ndi.binary_dilation(hands, iterations=3).astype(np.float32)
    for rr_ in np.arange(0.6, 0.95, 0.01):
        xs = pcx + rr_ * R * np.cos(th)
        ys = pcy - rr_ * R * np.sin(th)
        vals.append(ndi.map_coordinates(g, [ys, xs], order=1))
        wts.append(1 - ndi.map_coordinates(hm, [ys, xs], order=0))
    P = np.asarray(vals)
    Wt = np.asarray(wts)
    P = np.abs(P - np.median(P, axis=1, keepdims=True)) * Wt
    prof = P.sum(0) - P.sum(0).mean()
    z = np.sum(prof * np.exp(-1j * 12 * th))
    strength = abs(z) / (np.abs(prof).sum() + 1e-9)
    phase = -math.degrees(math.atan2(z.imag, z.real)) / 12
    phase = (phase + 15) % 30 - 15
    if strength < 0.12 or abs(phase) > 6:
        return 0.0
    return phase


def _logo(rest, ux_, vy_, R):
    """The watch's own applied logo at 12 (SEIKO, TLCO): the first line of
    tall letters under the 12 o'clock marker, kept whole (a word a hand
    splits too). Printed lines (OYSTER PERPETUAL and the like) are about half
    as tall and go with the old dial. Hour markers are left out by radius.
    A logo found only as outlines (a light logo on a light dial) is dropped:
    half a word left on the new dial is worse than none."""
    none = np.zeros_like(rest)
    rad = np.hypot(ux_, vy_)
    upper = rest & (vy_ < -0.12) & (vy_ > -0.6) & (np.abs(ux_) < 0.45) & (rad < 0.58)
    if not upper.any():
        return none, "none"
    # letters join into lines (side by side), lines stay apart (one above another)
    k = max(2, int(R * 0.03))
    words = ndi.binary_dilation(upper, structure=np.ones((3, 2 * k + 1), bool))
    lab_, n = ndi.label(words)
    groups = []
    for i, sl in enumerate(ndi.find_objects(lab_), start=1):
        g = (lab_[sl] == i) & upper[sl]
        if g.sum() < 0.0004 * math.pi * R * R:
            continue
        ys, xs = np.nonzero(g)
        gy = vy_[sl][ys, xs]
        gx = ux_[sl][ys, xs]
        groups.append({"i": i, "h": float(gy.max() - gy.min()), "yc": float((gy.max() + gy.min()) / 2),
                       "x0": float(gx.min()), "x1": float(gx.max()), "n": int(g.sum()),
                       "box": int((ys.max() - ys.min() + 1) * (xs.max() - xs.min() + 1))})
    tall = [g for g in groups if 0.07 <= g["h"] <= 0.24 and -0.58 < g["yc"] < -0.2]
    if not tall:
        return none, "none"
    top = min(tall, key=lambda g: g["yc"])
    line = [g for g in tall if abs(g["yc"] - top["yc"]) < 0.04]
    x0 = min(g["x0"] for g in line)
    x1 = max(g["x1"] for g in line)
    if x0 < -0.36 or x1 > 0.36 or (x1 - x0) > 0.62:
        return none, "too wide"
    out = np.isin(lab_, [g["i"] for g in line]) & upper
    if out.sum() > 0.05 * math.pi * R * R:
        return none, "too big"
    if sum(g["n"] for g in line) < 0.25 * sum(g["box"] for g in line):
        return none, "faint"
    return out, "kept"

# ---------------------------------------------------------------- the swap
def transplant(base, loose, geo, scale=SCALE, concentric=False):
    """The loose dial (prepare_loose or prepare_cutout) into the watch photo
    (analyse_base). Returns (picture, info, masks for the checks). With
    concentric, the loose dial is laid round the pivot at one even scale, as
    a real dial sits; without, it is stretched ray by ray to meet the visible
    rim (the sheet dials, whose outer edge is the table)."""
    t0 = time.time()
    (rx, ry, rr), (pvx, pvy) = geo["rim"], geo["pivot"]
    Wb, Hb = base.size
    pad = int(rr * 1.06) + 8
    x0, y0 = max(0, int(rx) - pad), max(0, int(ry) - pad)
    x1, y1 = min(Wb, int(rx) + pad + 1), min(Hb, int(ry) + pad + 1)
    b = np.asarray(base.crop((x0, y0, x1, y1))).astype(np.float32)
    h, w = b.shape[:2]
    pcx, pcy = pvx - x0, pvy - y0          # pivot in the crop
    rcx, rcy = rx - x0, ry - y0            # rim centre in the crop
    yy, xx = np.mgrid[:h, :w].astype(np.float64)
    qx, qy = xx - pcx, yy - pcy
    r = np.hypot(qx, qy)
    ux, uy = qx / np.maximum(r, 1e-9), qy / np.maximum(r, 1e-9)
    ex, ey = pcx - rcx, pcy - rcy
    eu = ex * ux + ey * uy
    d = -eu + np.sqrt(np.maximum(eu * eu - (ex * ex + ey * ey) + rr * rr, 1e-9))
    rho = r / d                            # 0 at the pivot, 1 on the visible rim
    inside = rho < 1.0

    M = dial_share(b, rr, pcx, pcy)
    # what the watch keeps: hands (joined to the pivot), logo at 12, its date
    dial_px = inside & (rho > 0.2) & (rho < 0.9)
    tD = max(14.0, 3.0 * float(np.median(M["D"][dial_px])))
    part = (M["cov"] > 0.5) | (M["D"] > tD)
    part = (ndi.binary_opening(part, iterations=1) | (M["cov"] > 0.9)) & inside
    H, solid, hinfo = find_hands(b, M, part, inside, pcx, pcy, rr)
    wheel = G.find_wheel(M["Lb"], rho, rr, pcx, pcy, avoid=ndi.binary_dilation(H, iterations=1))
    if wheel is not None:
        H &= ~ndi.binary_dilation(wheel["mask"], iterations=2)
        solid &= H
    # the watch's own turn: where its hour marks sit, near upright (store
    # photos are); a date window off its hour does not tilt the new dial
    base_turn = _base_turn(b, pcx, pcy, rr, H)
    # the watch's own upright frame, for the logo above the pivot
    u, v = qx / rr, qy / rr
    ca, sa = math.cos(math.radians(base_turn)), math.sin(math.radians(base_turn))
    ux_ = u * ca - v * sa
    vy_ = u * sa + v * ca
    rest = part & ~ndi.binary_dilation(H, iterations=2)
    if wheel is not None:
        rest &= ~ndi.binary_dilation(wheel["mask"], iterations=3)
    logo, logo_why = _logo(rest, ux_, vy_, rr)

    # the loose dial, resampled: pivot to its centre, the rim to SCALE inside its edge
    Rl, c = loose["R"], loose["c"]
    turn = loose["turn"] - base_turn
    phi = np.arctan2(-qy, qx) + math.radians(turn)
    if concentric:
        # where the opening sits off the pivot (a photo a touch off square,
        # the rehaut standing above the dial), the case simply covers more
        # of the dial on that side; the dial itself stays round the pivot
        rl = r / (scale * rr) * Rl
    else:
        rl = rho / scale * Rl
    lx = c + rl * np.cos(phi)
    ly = c - rl * np.sin(phi)
    lp = loose["px"]
    mag = rr * scale / Rl
    N = np.stack([ndi.map_coordinates(lp[..., ch], [ly, lx], order=3, mode="nearest")
                  for ch in range(3)], -1).clip(0, 255)
    if mag > 1.15:
        blur = ndi.gaussian_filter(N, (0.55 * mag, 0.55 * mag, 0))
        N = (N + 0.7 * (N - blur)).clip(0, 255)
    N_lin = to_lin(N)

    # the date: the watch's own wheel seen through the new window
    op = None
    if loose["opening"] is not None:
        op = ndi.map_coordinates(loose["opening"].astype(np.float32), [ly, lx], order=1) > 0.5
        op &= inside
    if op is not None and op.sum() > 20:
        ys, xs = np.nonzero(op)
        oy0, oy1, ox0, ox1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        tw, th_ = ox1 - ox0, oy1 - oy0
        if wheel is not None:
            bx0, by0, bx1, by1 = wheel["bbox"]
            mx, my = (bx1 - bx0) * 0.08, (by1 - by0) * 0.08
            src = b[int(by0 + my):int(by1 - my), int(bx0 + mx):int(bx1 - mx)]
            # the wheel shows bigger than the opening: show it at the opening's size
            wl_img = _wheel_patch(src, tw, th_)
        else:
            wl_img = _drawn_wheel(tw, th_)
        patch = np.zeros_like(N)
        patch[oy0:oy1, ox0:ox1] = wl_img
        # sunk below the dial: shade along the opening's upper and left edges
        dist = ndi.distance_transform_edt(op)
        shade = 1 - 0.35 * np.exp(-dist / max(1.0, 0.006 * rr))
        a_ = ndi.gaussian_filter(op.astype(np.float32), 0.6)[..., None]
        N_lin = N_lin * (1 - a_) + to_lin(patch) * shade[..., None] * a_

    # the rehaut's shadow on the edge of the dial
    edge_sh = 1 - 0.25 * np.exp(-np.maximum(1 - rho, 0) * rr / max(1.2, 0.01 * rr))
    N_lin = N_lin * edge_sh[..., None]

    # keep the watch's hands and logo over the new dial, edges unmixed by k
    keep = ndi.binary_dilation(H | logo, iterations=max(2, int(rr / 120)))
    keep_w = ndi.gaussian_filter(keep.astype(np.float32), 1.0)
    # inside a hand the watch is kept as it is, whatever its colour: a
    # polished hand can look like the dial it sits on
    solid_w = ndi.gaussian_filter(solid.astype(np.float32), 0.7)
    # round what is kept on a black, grey or white dial (no hue to unmix by),
    # k by brightness: a grey pixel between white letters on a black dial is
    # mostly dial, where a fixed ratio to the dial would call it part
    k_edge = M["k"] + (1 - M["wc"]) * (_edge_k(M, solid | part, rr) - M["kn"])
    k = np.clip(k_edge, 0, 1.5) * (1 - solid_w)
    s_ref = M["s_old"]
    if concentric and rr >= MATTE_MIN_R:
        # premium cutouts: hand and logo edges unmixed against their own
        # colour beside them, so no rim of the old dial is left round them
        km, ok, Bl = _matte(M["b_lin"], M["s_old"], solid | logo, part, rr)
        k = np.where(ok, km, k)
        s_ref = np.where(ok[..., None], Bl, s_ref)
    k = k[..., None]
    kept = M["b_lin"] + k * (N_lin - s_ref)
    out_lin = N_lin * (1 - keep_w[..., None]) + kept * keep_w[..., None]
    out = to_srgb(np.maximum(out_lin, 0))
    feather = max(1.0, rr / 300)
    alpha = np.clip((1.0 - rho) * rr / feather + 0.5, 0, 1)[..., None]
    out = b * (1 - alpha) + out * alpha
    final = base.copy()
    final.paste(Image.fromarray(out.clip(0, 255).round().astype(np.uint8)), (x0, y0))
    info = {"turn": round(float(turn), 2), "base_turn": round(float(base_turn), 2),
            "wheel": wheel is not None, "opening": op is not None,
            "hands_px": int(H.sum()), "hands_filled_px": hinfo["filled_px"],
            "hands_share": round(float(H.sum()) / (math.pi * rr * rr), 4),
            "hands_reach": hinfo["longest"],
            "logo_px": int(logo.sum()), "logo": logo_why,
            "dial_r_px": round(float(rr), 1), "enlarged": round(float(mag), 2),
            "pivot_off_px": round(math.hypot(pvx - rx, pvy - ry), 1),
            "seconds": round(time.time() - t0, 2)}
    return final, info, {"x0": x0, "y0": y0, "solid": solid}


def _checks(base, final, geo, maps):
    """What the picture can be measured against: the original photo outside
    the dial, and the original's own hands inside it."""
    rx, ry, rr = geo["rim"]
    a = np.asarray(base).astype(np.int16)
    o = np.asarray(final).astype(np.int16)
    differs = np.abs(a - o).max(-1) > 0
    yy, xx = np.mgrid[:a.shape[0], :a.shape[1]]
    region = np.hypot(xx - rx, yy - ry) < rr + max(1.0, rr / 300) + 2
    solid = maps["solid"]
    x0, y0 = maps["x0"], maps["y0"]
    h, w = solid.shape
    core = ndi.binary_erosion(solid, iterations=1)
    kept = None
    if core.any():
        ca = lab(a[y0:y0 + h, x0:x0 + w].astype(np.float32))[core]
        co = lab(o[y0:y0 + h, x0:x0 + w].astype(np.float32))[core]
        kept = round(100.0 * float(np.mean(np.sqrt(((ca - co) ** 2).sum(-1)) < 2.0)), 1)
    return {"outside_changed_px": int((differs & ~region).sum()), "hands_kept_pct": kept}


CUTOUT_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "colourways", "sheets")


def _cutout_path(sheet_path, dial):
    """The premium cutout for this job's dial, when there is one: dial says
    so itself, or the job folder's dial.json names a sheet dial that has a
    cutout-<n>.png beside it. None means the sheet photo's own crop."""
    if dial.get("cutout"):
        return sheet_path
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(sheet_path)), "dial.json")) as fh:
            d = json.load(fh)
        p = os.path.join(CUTOUT_ROOT, str(int(d["sheet_id"])), "cutout-%d.png" % int(d["n"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return p if os.path.exists(p) else None


def swap(base_path, sheet_path, dial, out_path):
    """The whole job for one picture. Returns one JSON-ready dict: ok with the
    numbers, or ok False with `why` in plain words."""
    t0 = time.time()
    icc = Image.open(base_path).info.get("icc_profile")
    base = C._open(base_path)
    geo, why = analyse_base(base)
    if not geo:
        if why == "not round":
            return {"ok": False, "refused": "not_round",
                    "why": "This watch's dial is not round (a tank, square or crash shape), "
                           "so a round loose dial cannot be fitted to it."}
        return {"ok": False, "refused": "no_dial",
                "why": "No round dial was found in this watch photo. Use a front-on photo "
                       "of the watch, like the store's product photos."}
    cutout = _cutout_path(sheet_path, dial)
    if cutout:
        loose = prepare_cutout(cutout, TRACK_AT * geo["rim"][2])
        if loose is None:
            return {"ok": False, "refused": "no_loose_dial",
                    "why": "The minute dots round that dial cutout could not be read, so it "
                           "cannot be sized to this watch. Use a sharper cutout of the dial."}
        final, info, maps = transplant(base, loose, geo, scale=TRACK_AT, concentric=True)
    else:
        sheet = C._open(sheet_path)
        W, H = sheet.size
        circle = {"x": float(dial["fx"]) * W, "y": float(dial["fy"]) * H, "r": float(dial["fr"]) * W}
        loose = prepare_loose(np.asarray(sheet).astype(np.float32), circle)
        if loose is None:
            return {"ok": False, "refused": "no_loose_dial",
                    "why": "The edge of that loose dial could not be traced on the sheet photo. "
                           "Tap the dial on the sheet again, or use a sharper photo of the dials."}
        final, info, maps = transplant(base, loose, geo)
    if info["hands_reach"] < MIN_HANDS_REACH or info["hands_share"] > MAX_HANDS_SHARE:
        return {"ok": False, "refused": "no_hands", "info": info,
                "why": "The hands on this watch could not be told apart from its dial, so "
                       "the new dial would cover them. Use a sharper, larger photo of the watch."}
    info.update(_checks(base, final, geo, maps))
    C._save_jpeg(final, out_path, 95, icc)
    rx, ry, rr = geo["rim"]
    rect = loose["rect"]
    info.update({"ok": True, "engine": "code",
                 "dial_circle": {"x": round(float(rx), 1), "y": round(float(ry), 1),
                                 "r": round(float(rr), 1)},
                 "loose_dial": {"r_px": int(loose["R"]), "how": rect.get("how"),
                                "turn": round(float(loose["turn"]), 2),
                                "turn_strength": round(float(loose["turn_strength"]), 3),
                                "window": loose["opening"] is not None,
                                "cleaned_px": int(loose["foreign_px"])},
                 "size": list(final.size), "total_seconds": round(time.time() - t0, 2)})
    if cutout:
        info["loose_dial"].update({k: rect[k] for k in ("track_px", "squash", "dots", "shrunk")})
    return info


if __name__ == "__main__":
    import sys
    print(json.dumps(swap(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4])))
