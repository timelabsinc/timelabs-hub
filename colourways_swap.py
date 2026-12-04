#!/usr/bin/env python3
"""Colourways: the dial swap done in code. Runs under venv-imaging (numpy,
scipy, Pillow); colourways_img.py's `swap` command calls swap() below.

What it does. A loose dial on the dial-sheet photo goes onto a store watch
photo without any image model. Every pixel outside the watch's dial stays
exactly as it was. Inside the dial, the watch keeps its own hands, markers,
logo, date window and the shadows they cast; only the dial surface changes:
to the loose dial's colour from the centre to the edge (a fume dial stays a
fume), its texture strength, and its print colour (white print on a dark dial
turns dark on a white one).

So it is exact when the loose dial is the same design as the watch's dial,
which is the case it is made for (the SEIJUST Geometric family and its loose
dials). On another design the picture is that watch's own dial in the new
colour; the page says so beside every picture.

How one pixel changes. In linear light a dial pixel is b = k * s + rest:
s is the plain dial colour at that spot, k how much of the pixel is dial
(1 on the plain surface, above 1 on a shine, below 1 in a shadow, 0 on steel)
and rest is light that is not the dial's colour. The new pixel is
b + k * (s_new - s_old): steel keeps its pixels, a shadow darkens the new
colour as it darkened the old, a marker's soft edge unmixes by itself, and a
polished hand reflecting the dial picks up the new colour.

k comes from colour on a coloured dial (how much of the pixel's colour is
the dial's hue, by least squares with a pull toward 1 as large as the JPEG
noise) and from brightness on a black or grey dial (which has no hue to go
by). A blend of the two covers dials in between.

When it says no, in plain words, rather than making a bad picture:
  - no round dial found in the watch photo;
  - the loose dial's edge cannot be traced on the sheet;
  - the hands and markers cannot be told from the dial (light dials, where
    steel and dial are about as bright as each other);
  - the new colour still misses the loose dial by more than MAX_MISS before
    the final correction (the Geometric family misses by 0.4 to 7.3).
"""
import json
import math
import time

import numpy as np
from PIL import Image
from scipy import ndimage as ndi

import colourways_img as C

# Refusal lines, from 30 store photos x 3 sheet dials (4 Dec 2026): the
# Geometric family's parts cover ~0.15 of the dial and its colour misses by
# at most 7.3 before correction; light dials find 0.000 to 0.026 parts.
MIN_PARTS = 0.05
MAX_MISS = 12.0
# The loose dial's size against the dial visible in the watch photo (the
# case's rehaut hides its outer edge). Assumed, not measured per watch.
SCALE = 1.035
LUM = np.array([0.2126, 0.7152, 0.0722], np.float32)


# ------------------------------------------------------------- colour maths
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


# ----------------------------------------------------------------- profiles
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


def _surface_lab(L, inside, R, cx, cy):
    """A loose dial's own surface colour at every pixel, markers and print
    left out: ring medians plus a smooth remainder for the photo's light."""
    h, w = L.shape[:2]
    yy, xx = np.mgrid[:h, :w]
    rho = np.hypot(xx - cx, yy - cy) / R
    Q1 = ring_profile(L, cx, cy, R, inside, bins=128)
    res = L - sample_profile(Q1, rho)
    d = np.sqrt(res[..., 0] ** 2 + 2 * (res[..., 1:] ** 2).sum(-1))
    keep = inside & (d < max(10.0, 2.5 * float(np.median(d[inside]))))
    Q = ring_profile(L, cx, cy, R, keep, bins=128)
    res = L - sample_profile(Q, rho)
    res[~keep] = 0.0
    s = max(1, int(round(R / 90)))
    small = res[::s, ::s]
    win = max(5, int(round(R * 0.28 / s)) | 1)
    sm = np.stack([ndi.median_filter(small[..., c], size=win, mode="nearest") for c in range(3)], -1)
    sm = np.stack([ndi.gaussian_filter(sm[..., c], win / 6) for c in range(3)], -1)
    up = np.stack([np.asarray(Image.fromarray(sm[..., c].astype(np.float32), "F")
                              .resize((w, h), Image.BILINEAR)) for c in range(3)], -1)
    return sample_profile(Q, rho) + up, Q, rho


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


# ------------------------------------------------------------ the loose dial
def _fit_ellipse(px, py):
    """Algebraic least-squares conic fit; returns centre, axes, angle."""
    D = np.c_[px * px, px * py, py * py, px, py, np.ones_like(px)]
    _, _, V = np.linalg.svd(D, full_matrices=False)
    A, B, Cc, Dd, E, F = V[-1]
    den = B * B - 4 * A * Cc
    if den >= 0:
        return None
    x0 = (2 * Cc * Dd - B * E) / den
    y0 = (2 * A * E - B * Dd) / den
    num = 2 * (A * E * E + Cc * Dd * Dd - B * Dd * E + den * F)
    s = math.sqrt((A - Cc) ** 2 + B * B)
    a1 = -math.sqrt(abs(num * (A + Cc + s))) / den
    a2 = -math.sqrt(abs(num * (A + Cc - s))) / den
    th = 0.5 * math.atan2(-B, Cc - A)
    return x0, y0, abs(a1), abs(a2), th


def _rim_points(edge, cx, cy, r, n=180, lo=0.9, hi=1.1):
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
    rs = np.arange(r * lo, r * hi, 0.5)
    xs = cx + np.outer(np.cos(ang), rs)
    ys = cy + np.outer(np.sin(ang), rs)
    vals = ndi.map_coordinates(edge, [ys.clip(0, edge.shape[0] - 1),
                                      xs.clip(0, edge.shape[1] - 1)], order=1)
    best = vals.argmax(1)
    strength = vals[np.arange(n), best]
    keep = strength >= np.percentile(strength, 30)
    rr = rs[best]
    return cx + np.cos(ang) * rr, cy + np.sin(ang) * rr, keep


def cut_dial(sheet, circle):
    """The loose dial as an upright circle on a square, at the sheet's own
    resolution. A dial photographed at a slant is an ellipse: its rim is
    fitted and stretched back to a circle along the ellipse's own axes, with
    no turn. Returns (pixels, inside mask, info) or None."""
    a = np.asarray(sheet).astype(np.float32)
    edge = C._edge(C._lum(a), 1.2)
    px, py, keep = _rim_points(edge, circle["x"], circle["y"], circle["r"])
    el = _fit_ellipse(px[keep], py[keep])
    if not el:
        return None
    # one more round with the outliers (a pen line, a neighbour) dropped
    x0, y0, A, B, th = el
    ct, st = np.cos(th), np.sin(th)
    u = (px - x0) * ct + (py - y0) * st
    v = -(px - x0) * st + (py - y0) * ct
    resid = np.abs(np.sqrt((u / A) ** 2 + (v / B) ** 2) - 1)
    k2 = keep & (resid < 0.01)
    if k2.sum() > 40:
        el = _fit_ellipse(px[k2], py[k2]) or el
    x0, y0, A, B, th = el
    if not (0.5 * circle["r"] < math.sqrt(A * B) < 1.5 * circle["r"]) or max(A, B) / min(A, B) > 1.6:
        return None
    R = int(round(math.sqrt(A * B)))
    n = 2 * R + 1
    yy, xx = np.mgrid[:n, :n].astype(np.float32)
    u, v = (xx - R) / R, (yy - R) / R
    ct, st = math.cos(th), math.sin(th)
    m11 = A * ct * ct + B * st * st
    m22 = A * st * st + B * ct * ct
    m12 = (A - B) * ct * st
    sx = x0 + m11 * u + m12 * v
    sy = y0 + m12 * u + m22 * v
    out = np.stack([ndi.map_coordinates(a[..., ch], [sy, sx], order=3, mode="nearest")
                    for ch in range(3)], -1)
    inside = np.hypot(u, v) <= 1.0
    return out.clip(0, 255), inside, {"R": R, "slant": round(max(A, B) / min(A, B), 3)}


def read_loose_dial(pixels, inside, R):
    """What the swap takes from the loose dial: its colour from the centre to
    the edge (Lab), how strongly its surface texture varies, and its print
    colour (None when too little print shows)."""
    n = pixels.shape[0]
    c = (n - 1) / 2
    La = lab(pixels)
    S, Q, rho = _surface_lab(La, inside, R, c, c)
    res = La - S
    D = np.sqrt(res[..., 0] ** 2 + 2 * (res[..., 1:] ** 2).sum(-1))
    plain = inside & (D < 18)              # not a marker, print, hole or pen line
    prof = ring_profile(S, c, c, R, plain)
    tex = float(np.std(res[..., 0][plain & (rho < 0.85)]))
    # the print: thin marks (text, minute dots) on the surface
    mark = inside & (D >= 26) & (rho > 0.15) & (rho < 0.97)
    lab_, k = ndi.label(mark)
    thin = np.zeros_like(mark)
    if k:
        dt = ndi.distance_transform_edt(mark)
        thick = ndi.maximum(dt, lab_, range(1, k + 1))
        size = ndi.sum(mark, lab_, range(1, k + 1))
        ok = np.zeros(k + 1, bool)
        ok[1:] = (thick <= 2.0) & (size >= 2) & (size <= 0.004 * np.pi * R * R)
        thin = ok[lab_]
    print_lab = None
    if thin.sum() >= 30:
        Lp = La[thin]
        darker = float(np.median(Lp[:, 0] - S[thin][:, 0])) < 0
        # a photo this small blurs print into the dial: its truest colour is
        # the far end of what the marks show
        q = 15 if darker else 85
        edge_q = np.percentile(Lp[:, 0], q)
        core = Lp[(Lp[:, 0] <= edge_q) if darker else (Lp[:, 0] >= edge_q)]
        print_lab = np.median(core, axis=0).tolist()
    return prof, tex, print_lab


# --------------------------------------------------------- the watch's dial
_ANG = np.linspace(0, 2 * np.pi, 360, endpoint=False)


def _ring(img, cx, cy, r):
    xs = (cx + r * np.cos(_ANG)).round().astype(int).clip(0, img.shape[1] - 1)
    ys = (cy + r * np.sin(_ANG)).round().astype(int).clip(0, img.shape[0] - 1)
    return img[ys, xs]


def _colour_step(a, b):
    La, Lb = a.mean(-1, keepdims=True), b.mean(-1, keepdims=True)
    ch = (a - La) - (b - Lb)
    return np.sqrt(((La - Lb)[..., 0]) ** 2 + 2 * (ch ** 2).sum(-1))


def find_dial(im):
    """The dial of a front-on product photo: the innermost strong circle
    whose colour does not carry on past it (a printed track is a circle too,
    with dial on both sides). Returns ({"x","y","r"}, None) or (None, why)."""
    fr = C.head_frame(im)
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
        cands.append({"r": r, "x": x, "y": y, "same": float((near.min(0) < 26).mean())})
    cands.sort(key=lambda c: c["r"])
    pick = next((c for c in cands if c["same"] < 0.5), None)
    if not pick:
        return None, "no dial edge"
    return {"x": pick["x"] / s, "y": pick["y"] / s, "r": pick["r"] / s}, None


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


def _print_marks(Lb, Ls, cov, inside, rho, R):
    """Printed words and minute dots, as one mask. Letters are grouped into
    words first, so a word is never half recoloured; a word is print when its
    strokes are thin (an applied logo's bevelled letters are thicker) and a
    dot is print when it is small. Sizes are for a 290 px dial, scaled."""
    dL = Lb[..., 0] - Ls[..., 0]
    part = inside & (cov > 0.5) & (np.abs(dL) > 20) & (rho > 0.13)
    words = ndi.binary_dilation(part, iterations=2)
    wl, nw = ndi.label(words)
    wl = wl * part
    if not nw:
        return np.zeros_like(part)
    idx = np.arange(1, nw + 1)
    dt = np.zeros(part.shape, np.float32)
    lab_, _ = ndi.label(part)
    for i, sl in enumerate(ndi.find_objects(lab_), start=1):
        if sl is not None:
            m = lab_[sl] == i
            dt[sl][m] = ndi.distance_transform_edt(np.pad(m, 1))[1:-1, 1:-1][m]
    size = ndi.sum(part, wl, idx)
    meandt = ndi.mean(dt, wl, idx)
    maxdt = ndi.maximum(dt, wl, idx)
    area = math.pi * R * R
    s = R / 290.0
    small = size <= 0.002 * area
    thin_word = ((((meandt <= 1.6 * s) & small) | ((meandt <= 1.45 * s) & ~small))
                 & (maxdt <= 4.2 * s) & (size <= 0.02 * area))
    dot = (size <= 0.0003 * area) & (maxdt <= 4.2 * s)
    ok = np.zeros(nw + 1, bool)
    ok[1:] = thin_word | dot
    return ok[wl] & part


# ----------------------------------------------------------------- the swap
def recolour(base, cx, cy, R, prof_new, tex_new=None, print_new=None, scale=SCALE):
    """The watch photo with its dial surface changed to prof_new. Returns
    (picture, info, maps); maps hold what the checks need."""
    t0 = time.time()
    W, H = base.size
    pad = int(R * 1.06) + 6
    x0, y0 = max(0, int(cx) - pad), max(0, int(cy) - pad)
    x1, y1 = min(W, int(cx) + pad + 1), min(H, int(cy) + pad + 1)
    b = np.asarray(base.crop((x0, y0, x1, y1))).astype(np.float32)
    h, w = b.shape[:2]
    ccx, ccy = cx - x0, cy - y0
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
    # JPEG keeps colour at half size, so thin white print on a green dial
    # comes out green-tinged and the colour split reads it as dial. Bright
    # parts are told best by brightness, shadows and dark facets by colour:
    # on a coloured dial take whichever says "less dial".
    near_part = ndi.binary_dilation(cov_n > 0.02, iterations=2)
    k = wc * np.where(near_part, np.minimum(kc, kn), kc) + (1 - wc) * kn
    # dark parts (black print on a light coloured dial) are dark AND hold no
    # dial colour; a shadow holds it
    rest = np.maximum(b_lin - kc[..., None] * s_old, 0) @ LUM
    no_colour = np.clip(rest / np.maximum(b_lin @ LUM, 1e-5), 0, 1)
    dL = Lb[..., 0] - Ls[..., 0]
    cov_dark = wc * no_colour * np.clip((-dL - 15) / 15, 0, 1)
    # on a coloured dial a part holds almost no dial colour and is not a
    # shadow: this finds steel even where it is only ~3x the dial's light
    ratio = (b_lin @ LUM) / np.maximum(s_old @ LUM, 1e-5)
    cov_k = wc * np.clip((0.5 - kc) / 0.4, 0, 1) * np.clip((ratio - 0.8) / 0.4, 0, 1)
    cov = np.maximum(np.maximum(cov_n, cov_dark), cov_k)
    # Within a JPEG block of a part, a dark dial shows ringing, not shade:
    # the ratio there is noise and would paint dark halos round markers and
    # dots once the new colour is light. There the dial share keeps at least
    # 85% of its own level nearby (texture troughs stay, deep dips go).
    partm = cov > 0.5
    near = ndi.binary_dilation(partm, iterations=8)
    plainm = inside & ~near
    k_loc = (ndi.gaussian_filter(np.where(plainm, k, 0).astype(np.float32), 8.0)
             / np.maximum(ndi.gaussian_filter(plainm.astype(np.float32), 8.0), 1e-3))
    dark = np.clip((40.0 - Ls[..., 0]) / 15.0, 0, 1)
    band = near & ~partm & inside
    k = np.where(band, k + dark * np.maximum(0.85 * k_loc - k, 0), k)
    k[~inside] = 0.0
    cov[~inside] = 1.0
    dialw = np.clip(k, 0, 1) * (1 - np.clip(cov, 0, 1)) * inside   # how much is dial

    P = sample_profile(prof_new, rho / scale)
    # this photo's own light, as a ratio; near black it cannot be measured
    eps = 0.004
    light = (s_old @ LUM + eps) / (to_lin(rgb(sample_profile(Q, rho))) @ LUM + eps)
    s_new = to_lin(rgb(P)) * np.clip(light, 0.5, 2.0)[..., None]
    # a white dial shows its pattern as shade, not as glare brighter than
    # white: on a light new colour, k stops at 1
    Yn = s_new @ LUM
    kcap = np.minimum(np.clip(0.9 / np.maximum(Yn, 1e-4), 1, 8),
                      1 + 7 * np.clip((0.30 - Yn) / 0.15, 0, 1))
    k = np.minimum(k, kcap)
    # where the photo's dial is nearly black, JPEG kept only flat 8x8 blocks;
    # brightened to a light colour the blocks would show. Smooth the dial
    # share there, only where no pattern is left (under ~1.5 levels of local
    # spread) and as far as a one-level step would show on the new colour.
    Ln0 = lab(to_srgb(s_new))[..., 0]
    rel = (_dlin(s_srgb) @ LUM) / np.maximum(s_old @ LUM, 1e-5)
    step_L = (Ln0 + 16) / 3 * rel * 2
    plain = inside & (cov < 0.15)
    yb = b @ LUM
    m7 = ndi.uniform_filter(yb, 7)
    loc_std = np.sqrt(np.maximum(ndi.uniform_filter(yb * yb, 7) - m7 * m7, 0))
    wsm = np.clip((3.0 - loc_std) / 1.5, 0, 1) * np.clip((step_L - 1.5) / 3.0, 0, 1) * plain
    if wsm.max() > 0:
        sig = max(4.0, R / 50)
        m = plain.astype(np.float32)
        k_s = ndi.gaussian_filter(k * m, sig) / np.maximum(ndi.gaussian_filter(m, sig), 1e-3)
        k = k + wsm * (k_s - k)
    out_lin = b_lin + k[..., None] * (s_new - s_old)
    # on the plain dial, what k x colour does not explain keeps only its
    # brightness: the old dial's hue cannot survive in the shine
    rest = b_lin - k[..., None] * s_old
    out_lin = out_lin - dialw[..., None] * (rest - (rest @ LUM)[..., None])
    # a darker new colour can overshoot a channel below zero: ease such a
    # pixel toward grey of the same brightness instead of clipping its hue
    Yo = out_lin @ LUM
    neg = out_lin.min(-1) < 0
    if neg.any():
        o, y = out_lin[neg], np.maximum(Yo[neg], 1e-5)[:, None]
        t = np.clip((-o / np.maximum(y - o, 1e-6)).max(-1), 0, 1)[:, None]
        out_lin[neg] = np.maximum(o + t * (y - o), 0)
    info = {"grey_dial": round(1 - float(np.median(wc[inside])), 2),
            "parts_share": round(float(np.mean(cov[inside & (rho > 0.2)] > 0.5)), 3),
            "smoothed_share": round(float(np.mean(wsm[inside] > 0.5)), 3)}

    out = to_srgb(out_lin)
    # texture as strong as on the real dial: scale the lightness detail
    # (this pixel against the plain new colour) to the measured strength
    if tex_new is not None:
        Lo = lab(out)
        Ln = lab(to_srgb(s_new))[..., 0]
        dialpx = ndi.binary_erosion(inside & (cov < 0.15) & (k > 0.5), iterations=2)
        wgt = ndi.gaussian_filter(dialpx.astype(np.float32), 1.0) * inside
        hp = Lo[..., 0] - Ln
        sel = dialpx & (rho > 0.2) & (rho < 0.85)
        cur = float(np.std(hp[sel])) if sel.any() else 0.0
        g = float(np.clip(tex_new / max(cur, 1e-3), 0.25, 1.6))
        Lo[..., 0] = Ln + hp * (1 + (g - 1) * wgt)
        out = np.where(wgt[..., None] > 0, rgb(Lo), out)
        info["texture_gain"] = round(g, 2)

    # measure the result's plain colour ring by ring and close what is left
    # of the gap to the real dial, on dial pixels only (parts keep theirs)
    Lo = lab(out)
    _, Qo, _, _ = plain_surface(Lo, inside, R, ccx, ccy)
    rr = (np.arange(128) + 0.5) / 128
    gap = sample_profile(prof_new, rr / scale) - Qo
    gap = np.stack([ndi.gaussian_filter1d(gap[:, c], 3, mode="nearest") for c in range(3)], -1)
    Lo = Lo + sample_profile(gap, rho) * dialw[..., None]
    out = np.where(inside[..., None], rgb(Lo), out)
    info["colour_miss_before_fix"] = round(float(np.median(np.sqrt((gap[32:122] ** 2).sum(-1)))), 1)

    # print takes the real dial's print colour when that is clearly different
    pm = np.zeros_like(inside)
    if print_new is not None:
        marks = _print_marks(Lb, Ls, cov, inside, rho, R)
        if marks.sum() >= 40:
            core = marks & (cov > 0.85)
            vals = Lb[core if core.sum() > 10 else marks]
            # thin strokes blur into the dial: judge the print by its far end
            lighter = float(np.median(vals[:, 0])) > float(np.median(Ls[marks][:, 0]))
            q = float(np.percentile(vals[:, 0], 90 if lighter else 10))
            if abs(q - float(print_new[0])) > 30:
                pm = marks
                near = ndi.binary_dilation(pm, iterations=2) & inside
                pr_lin = to_lin(rgb(np.asarray(print_new, np.float32)[None, None, :]))[0, 0]
                c = np.clip(cov, 0, 1)[..., None]
                # print is flat: no shadow under it, so its fringe is new dial
                mix = c * pr_lin + (1 - c) * s_new
                out = np.where(near[..., None], to_srgb(mix), out)
                info["print_recoloured"] = {"from_L": round(q, 1), "to_L": round(float(print_new[0]), 1)}

    feather = max(1.5, R / 250)
    alpha = np.clip((1.0 - rho) * R / feather + 0.5, 0, 1)[..., None]
    out = b * (1 - alpha) + out * alpha
    final = base.copy()
    final.paste(Image.fromarray(out.clip(0, 255).round().astype(np.uint8)), (x0, y0))
    info["seconds"] = round(time.time() - t0, 2)
    return final, info, {"cov": cov, "print": pm, "x0": x0, "y0": y0, "rho": rho}


def _checks(base, final, maps, R):
    """What the picture can be measured against: the original photo outside
    the dial, and the original's own hands, markers and logo inside it."""
    x0, y0, rho = maps["x0"], maps["y0"], maps["rho"]
    h, w = rho.shape
    a = np.asarray(base).astype(np.int16)
    o = np.asarray(final).astype(np.int16)
    differs = np.abs(a - o).max(-1) > 0
    region = np.zeros(differs.shape, bool)
    region[y0:y0 + h, x0:x0 + w] = rho < 1.0 + (max(1.5, R / 250) + 1) / R
    outside_changed = int((differs & ~region).sum())
    parts = ndi.binary_erosion(maps["cov"] >= 0.95, iterations=1) & (rho < 0.98)
    parts &= ~ndi.binary_dilation(maps["print"], iterations=3)
    kept = None
    if parts.any():
        ca = lab(a[y0:y0 + h, x0:x0 + w].astype(np.float32))[parts]
        co = lab(o[y0:y0 + h, x0:x0 + w].astype(np.float32))[parts]
        kept = round(100.0 * float(np.mean(np.sqrt(((ca - co) ** 2).sum(-1)) < 2.0)), 1)
    return {"outside_changed_px": outside_changed, "parts_kept_pct": kept}


def swap(base_path, sheet_path, dial, out_path):
    """The whole job for one picture. Returns one JSON-ready dict: ok with the
    numbers, or ok False with `why` in plain words."""
    t0 = time.time()
    icc = Image.open(base_path).info.get("icc_profile")
    base = C._open(base_path)
    sheet = C._open(sheet_path)
    W, H = sheet.size
    circle = {"x": float(dial["fx"]) * W, "y": float(dial["fy"]) * H, "r": float(dial["fr"]) * W}
    found, _ = find_dial(base)
    if not found:
        return {"ok": False, "refused": "no_dial",
                "why": "No round dial was found in this watch photo. The code swap needs a "
                       "front-on photo of a round dial on a plain backdrop."}
    cut = cut_dial(sheet, circle)
    if not cut:
        return {"ok": False, "refused": "no_loose_dial",
                "why": "The edge of that loose dial could not be traced on the sheet photo. "
                       "Tap the dial on the sheet again, or use a sharper photo of the dials."}
    pixels, inside, cinfo = cut
    prof, tex, print_lab = read_loose_dial(pixels, inside, cinfo["R"])
    final, info, maps = recolour(base, found["x"], found["y"], found["r"], prof, tex, print_lab)
    if info["parts_share"] < MIN_PARTS:
        return {"ok": False, "refused": "no_parts", "info": info,
                "why": "On this watch the hands and markers are too close in brightness to the "
                       "dial to be told apart, so the swap would paint over them. The code swap "
                       "works on darker dials, like the SEIJUST Geometric ones."}
    if info["colour_miss_before_fix"] > MAX_MISS:
        return {"ok": False, "refused": "colour_miss", "info": info,
                "why": "The new colour could not be matched closely on this photo, so the "
                       "picture would not show the real dial. The code swap works best on dark "
                       "dials like the SEIJUST Geometric ones."}
    info.update(_checks(base, final, maps, found["r"]))
    C._save_jpeg(final, out_path, 95, icc)
    info.update({"ok": True, "engine": "code",
                 "dial_circle": {k: round(v, 1) for k, v in found.items()},
                 "loose_dial": {"r_px": cinfo["R"], "slant": cinfo["slant"],
                                "texture": round(tex, 2),
                                "print_L": round(print_lab[0], 1) if print_lab else None},
                 "size": list(final.size), "total_seconds": round(time.time() - t0, 2)})
    return info


if __name__ == "__main__":
    import sys
    print(json.dumps(swap(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4])))
