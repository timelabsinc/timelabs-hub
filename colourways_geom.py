#!/usr/bin/env python3
"""Colourways: the geometry behind the dial swap (colourways_swap.py).

The loose dial on a dial-sheet photo is seldom square to the camera: its
minute track (dots printed in a perfect circle) shows as an ellipse, and
where the true centre falls inside that ellipse tells the perspective.
rectify() turns the face back into an upright circle; turn_of() reads which
way its hour marks sit; find_opening() finds its date window. On the watch
photo, pivot() finds the hands' pivot and find_wheel() the date wheel.
"""
import math

import numpy as np
from scipy import ndimage as ndi

import colourways_img as C

TURN_MIN = 0.12        # below this the loose dial has no hour marks to read its turn from

# ------------------------------------------------------------- ellipses
def _conic(p):
    A, B, Cc, Dd, E, F = p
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


def fit_ellipse(px, py):
    """Least-squares ellipse through points (5 or more), on normalised
    coordinates so it stays well conditioned. (x0, y0, A, B, theta) or None."""
    if len(px) < 5:
        return None
    mx, my = float(px.mean()), float(py.mean())
    s = max(float(np.sqrt(((px - mx) ** 2 + (py - my) ** 2).mean())), 1e-6)
    x, y = (px - mx) / s, (py - my) / s
    D = np.c_[x * x, x * y, y * y, x, y, np.ones_like(x)]
    _, _, V = np.linalg.svd(D, full_matrices=True)
    el = _conic(V[-1])
    if el is None:
        return None
    x0, y0, A, B, th = el
    return x0 * s + mx, y0 * s + my, A * s, B * s, th


def ell_rho(el, px, py):
    """Each point's distance from the centre in units of the ellipse (1 on it)."""
    x0, y0, A, B, th = el
    ct, st = math.cos(th), math.sin(th)
    u = (px - x0) * ct + (py - y0) * st
    v = -(px - x0) * st + (py - y0) * ct
    return np.sqrt((u / A) ** 2 + (v / B) ** 2)


def ransac_ellipse(px, py, r_lo, r_hi, tol=0.006, iters=700, max_slant=1.2, seed=0):
    """The ellipse most points lie on, within tol (relative). (el, inliers) or None."""
    n = len(px)
    if n < 8:
        return None
    rng = np.random.default_rng(seed)
    best = None
    for _ in range(iters):
        idx = rng.choice(n, 5, replace=False)
        el = fit_ellipse(px[idx], py[idx])
        if not el:
            continue
        _, _, A, B, _ = el
        if not (r_lo < math.sqrt(A * B) < r_hi) or max(A, B) / min(A, B) > max_slant:
            continue
        inl = np.abs(ell_rho(el, px, py) - 1) < tol
        if best is None or inl.sum() > best[1].sum():
            best = (el, inl)
    if best is None:
        return None
    el = fit_ellipse(px[best[1]], py[best[1]]) or best[0]
    inl = np.abs(ell_rho(el, px, py) - 1) < tol
    if inl.sum() >= 6:
        el = fit_ellipse(px[inl], py[inl]) or el
    return el, int(inl.sum())


# ------------------------------------------------------------ loose dial
def _track_points(g, cx, cy, r):
    """Small round marks in the outer ring (minute dots), bright and dark."""
    s = max(1.0, r / 180 * 1.3)
    dog = ndi.gaussian_filter(g, s) - ndi.gaussian_filter(g, 3 * s)
    out = []
    for sign in (1, -1):
        d = sign * dog
        mx = ndi.maximum_filter(d, size=int(4 * s) | 1)
        pk = (d == mx) & (d > np.percentile(d, 99.0))
        ys, xs = np.nonzero(pk)
        rr = np.hypot(xs - cx, ys - cy)
        ok = (rr > 0.6 * r) & (rr < 1.0 * r)
        out.append((xs[ok].astype(float), ys[ok].astype(float)))
    return out


def face_from_edge(a, circle):
    """The loose dial's face as an ellipse in sheet pixels, from its edge
    alone (several candidate edges per ray, the ellipse most of them lie on),
    for a dial whose minute track is too faint to read. (ellipse, how)."""
    cx, cy, r = circle["x"], circle["y"], circle["r"]
    edge = C._edge(C._lum(a), 1.0)
    ang = np.linspace(0, 2 * np.pi, 360, endpoint=False)
    rs = np.arange(r * 0.85, r * 1.15, 0.5)
    xs = cx + np.outer(np.cos(ang), rs)
    ys = cy + np.outer(np.sin(ang), rs)
    vals = ndi.map_coordinates(edge, [ys, xs], order=1, mode="nearest")
    P = []
    for i in range(len(ang)):
        row = vals[i]
        pk = [j for j in range(1, len(row) - 1)
              if row[j] >= row[j - 1] and row[j] >= row[j + 1] and row[j] > 0.35 * row.max()]
        for j in sorted(pk, key=lambda j: -row[j])[:3]:
            P.append((xs[i, j], ys[i, j]))
    if len(P) < 8:
        return None, "none"
    P = np.asarray(P)
    res = ransac_ellipse(P[:, 0], P[:, 1], 0.8 * r, 1.2 * r, tol=0.006)
    if not res:
        return None, "none"
    return res[0], "edge"


def cut_face(a, el, out_r=None):
    """The face stretched back to an upright circle (no turn), as a square of
    side 2R+1. R is the ellipse's mean radius unless out_r is given."""
    x0, y0, A, B, th = el
    R = int(round(out_r or math.sqrt(A * B)))
    n = 2 * R + 1
    yy, xx = np.mgrid[:n, :n].astype(np.float32)
    u, v = (xx - R) / R, (yy - R) / R
    ct, st = math.cos(th), math.sin(th)
    m11 = A * ct * ct + B * st * st
    m22 = A * st * st + B * ct * ct
    m12 = (A - B) * ct * st
    sx = x0 + m11 * u + m12 * v
    sy = y0 + m12 * u + m22 * v
    px = np.stack([ndi.map_coordinates(a[..., ch], [sy, sx], order=3, mode="nearest")
                   for ch in range(3)], -1).clip(0, 255)
    return px, R


def _rect_extent(comp):
    """How well a blob fills its own tightest box, turned along its main axis
    (a turned window is still a rectangle). Also returns the box's aspect."""
    ys, xs = np.nonzero(comp)
    if len(xs) < 6:
        return 0.0, 1.0
    x, y = xs - xs.mean(), ys - ys.mean()
    cov = np.cov(np.vstack([x, y]))
    w, V = np.linalg.eigh(cov)
    best = (0.0, 1.0)
    base = math.atan2(V[1, 1], V[0, 1])
    for da in np.radians(np.arange(-12, 12.1, 3)):
        a = base + da
        u = x * math.cos(a) + y * math.sin(a)
        v = -x * math.sin(a) + y * math.cos(a)
        bw = u.max() - u.min() + 1
        bh = v.max() - v.min() + 1
        ext = len(xs) / (bw * bh)
        if ext > best[0]:
            best = (ext, max(bw, bh) / min(bw, bh))
    return best


def find_opening(La, rho, R):
    """The loose dial's date window opening (what shows through it): a dark
    rectangle closed in by a bright frame. dict or None."""
    L = La[..., 0]
    ring = (rho > 0.25) & (rho < 0.92)
    top = float(np.percentile(L[ring], 98))
    best = None
    for f, close in ((0.85, 0), (0.78, 0), (0.7, 0), (0.85, 1), (0.78, 1), (0.7, 1),
                     (0.62, 1), (0.78, 2), (0.62, 2)):
        bright = L > f * top
        if close:
            bright = ndi.binary_closing(bright, iterations=close)
        holes = ndi.binary_fill_holes(bright) & ~bright
        holes = ndi.binary_opening(holes, iterations=1)
        lab_, n = ndi.label(holes)
        if not n:
            continue
        for i, sl in enumerate(ndi.find_objects(lab_), start=1):
            comp = lab_[sl] == i
            a = float(comp.sum())
            h, w = comp.shape
            if not (0.003 * math.pi * R * R <= a <= 0.03 * math.pi * R * R):
                continue
            ext, asp = _rect_extent(comp)
            if asp > 2.2 or ext < 0.72:
                continue
            ys, xs = np.nonzero(comp)
            my, mx = ys.mean() + sl[0].start, xs.mean() + sl[1].start
            n_ = La.shape[0]
            c = (n_ - 1) / 2
            r = math.hypot(mx - c, my - c) / R
            if not (0.4 <= r <= 0.88):
                continue
            # frame round it: clearly brighter than the opening
            full = np.zeros(L.shape, bool)
            full[sl] = comp
            rim = ndi.binary_dilation(full, iterations=max(2, int(R * 0.02))) & ~full
            contrast = float(np.median(L[rim]) - np.median(L[full]))
            if contrast < 18:
                continue
            score = ext * contrast
            if best is None or score > best["score"]:
                best = {"score": score, "mask": full, "cx": mx, "cy": my, "rad": r,
                        "ang": math.degrees(math.atan2(-(my - c), mx - c)),
                        "bbox": (sl[1].start, sl[0].start, sl[1].stop, sl[0].stop)}
        if best:
            break
    return best


def _disk(r):
    y, x = np.mgrid[-r:r + 1, -r:r + 1]
    return (x * x + y * y) <= r * r


def find_wheel(Lb, rho, R, cx, cy, avoid=None, max_ang=25.0):
    """The watch's date window: a solid bright box (the date wheel) with the
    date printed dark inside it. Thin bright parts (hands, batons, a frame
    touching a marker) are opened away first. dict with the mask, or None."""
    L = Lb[..., 0]
    ring = (rho > 0.3) & (rho < 0.9)
    top = float(np.percentile(L[ring], 99.5))
    rad = max(1, int(round(0.03 * R)))
    best = None
    for f in (0.8, 0.72, 0.64, 0.56):
        bright = (L > f * top) & (rho < 0.95)
        if avoid is not None:
            bright &= ~avoid
        solid = ndi.binary_fill_holes(ndi.binary_closing(bright, iterations=1))
        solid = ndi.binary_opening(solid, structure=_disk(rad))
        lab_, n = ndi.label(solid)
        for i, sl in enumerate(ndi.find_objects(lab_), start=1):
            comp = lab_[sl] == i
            a = float(comp.sum())
            if not (0.004 * math.pi * R * R <= a <= 0.06 * math.pi * R * R):
                continue
            ext, asp = _rect_extent(comp)
            if asp > 2.6 or ext < 0.78:
                continue
            ys, xs = np.nonzero(comp)
            my, mx = ys.mean() + sl[0].start, xs.mean() + sl[1].start
            r = math.hypot(mx - cx, my - cy) / R
            if not (0.4 <= r <= 0.88):
                continue
            ang = math.degrees(math.atan2(-(my - cy), mx - cx))
            if abs(ang) > max_ang:
                continue
            # a date: something dark printed inside the bright box
            ink = float((L[sl][comp] < 0.55 * top).mean())
            if not (0.03 <= ink <= 0.5):
                continue
            score = ext * min(ink, 0.25)
            if best is None or score > best["score"]:
                full = np.zeros(L.shape, bool)
                full[sl] = comp
                best = {"score": score, "mask": full, "cx": mx, "cy": my, "rad": r,
                        "ang": ang,
                        "bbox": (sl[1].start, sl[0].start, sl[1].stop, sl[0].stop),
                        "ext": round(ext, 2), "ink": round(ink, 3)}
        if best:
            break
    return best


# --------------------------------------------------- perspective rectify
def conic_matrix(el):
    """3x3 conic of an ellipse (x0, y0, A, B, th): p^T C p = 0 on it."""
    x0, y0, A, B, th = el
    ct, st = math.cos(th), math.sin(th)
    # rotation into the axes frame, then (u/A)^2 + (v/B)^2 = 1
    T = np.array([[ct, st, -(ct * x0 + st * y0)],
                  [-st, ct, -(-st * x0 + ct * y0)],
                  [0, 0, 1.0]])
    D = np.diag([1 / A ** 2, 1 / B ** 2, -1.0])
    return T.T @ D @ T


def _ellipse_of(Cm):
    """(x0, y0, A, B, th) of a 3x3 conic matrix, or None."""
    a, b2, c = Cm[0, 0], Cm[0, 1], Cm[1, 1]
    d2, e2, f = Cm[0, 2], Cm[1, 2], Cm[2, 2]
    return _conic((a, 2 * b2, c, 2 * d2, 2 * e2, f))


def ideal_to_image(el, t):
    """For the image ellipse `el` of a circle and the image `t` of its true
    centre, a function mapping points of the ideal (unit circle) plane to
    image points: perspective undone by sending the centre's polar line (the
    plane's horizon) to infinity, then the remaining ellipse to a circle with
    no turn."""
    Cm = conic_matrix(el)
    tv = np.array([t[0], t[1], 1.0])
    l = Cm @ tv
    if abs(l[2]) < 1e-12:
        return None
    l = l / l[2]
    H1 = np.array([[1, 0, 0], [0, 1, 0], [l[0], l[1], 1.0]])
    H1i = np.linalg.inv(H1)
    C1 = H1i.T @ Cm @ H1i
    e1 = _ellipse_of(C1)
    if e1 is None:
        return None
    x1, y1, A1, B1, th1 = e1
    ct, st = math.cos(th1), math.sin(th1)
    m11 = A1 * ct * ct + B1 * st * st
    m22 = A1 * st * st + B1 * ct * ct
    m12 = (A1 - B1) * ct * st

    def f(u, v):
        X = x1 + m11 * u + m12 * v
        Y = y1 + m12 * u + m22 * v
        w = H1i[2, 0] * X + H1i[2, 1] * Y + H1i[2, 2]
        return (H1i[0, 0] * X + H1i[0, 1] * Y + H1i[0, 2]) / w, \
               (H1i[1, 0] * X + H1i[1, 1] * Y + H1i[1, 2]) / w
    return f


def _polar(g, f, rhos, nth=720):
    th = np.linspace(0, 2 * np.pi, nth, endpoint=False)
    U = np.outer(rhos, np.cos(th))
    V = -np.outer(rhos, np.sin(th))
    X, Y = f(U, V)
    return ndi.map_coordinates(g, [Y, X], order=1, mode="nearest")


def _sym_score(P):
    """How alike the ring looks turned by each whole hour (30 degrees)."""
    nth = P.shape[1]
    step = nth // 12
    a = P - P.mean(1, keepdims=True)
    s = 0.0
    for k in (1, 2, 3):
        b = np.roll(a, k * step, axis=1)
        s += float((a * b).sum() / np.sqrt((a * a).sum() * (b * b).sum() + 1e-9))
    return s / 3


def rectify(a, circle):
    """The loose dial's face as a perspective-corrected upright circle.
    Returns dict(px, R, how, centre_shift) or None."""
    cx, cy, r = circle["x"], circle["y"], circle["r"]
    g = C._lum(a)
    edge = C._edge(g, 1.0)
    best = None
    for xs, ys in _track_points(g, cx, cy, r):
        res = ransac_ellipse(xs, ys, 0.55 * r, 1.0 * r)
        if res and (best is None or res[1] > best[1]):
            best = res
    if not best or best[1] < 24:
        face, how = face_from_edge(a, circle)
        if face is None:
            return None
        px, R = cut_face(a, face)
        return {"px": px, "R": R, "how": how, "centre_shift": 0.0}
    el = best[0]
    x0, y0, A, B, th = el
    rt = math.sqrt(A * B)
    gs = ndi.gaussian_filter(g, 0.8)
    rhos = np.linspace(0.62, 1.12, 26)        # in track radii: markers and dots
    # coarse-to-fine search for the true centre's image
    t = (x0, y0)
    sc = None
    for span, step in ((0.12, 0.02), (0.025, 0.005), (0.006, 0.0015)):
        cands = np.arange(-span, span + 1e-9, step) * rt
        best_t = None
        for dx in cands:
            for dy in cands:
                tt = (t[0] + dx, t[1] + dy)
                f = ideal_to_image(el, tt)
                if f is None:
                    continue
                s = _sym_score(_polar(gs, f, rhos))
                if best_t is None or s > best_t[0]:
                    best_t = (s, tt)
        sc, t = best_t
    f = ideal_to_image(el, t)
    # the face edge, in track radii, from the rectified edge strength
    ss = np.arange(1.0, 1.35, 0.002)
    Pe = _polar(edge, f, ss)
    prof = np.percentile(Pe, 40, axis=1)
    rf = float(ss[int(np.argmax(prof))])
    R = int(round(rt * rf))
    n = 2 * R + 1
    yy, xx = np.mgrid[:n, :n].astype(np.float64)
    u, v = (xx - R) / R * rf, (yy - R) / R * rf
    X, Y = f(u, v)
    px = np.stack([ndi.map_coordinates(a[..., ch], [Y, X], order=3, mode="nearest")
                   for ch in range(3)], -1).clip(0, 255)
    return {"px": px, "R": R, "how": "perspective", "track_points": best[1],
            "track_scale": round(rf, 3), "symmetry": round(sc, 3),
            "centre_shift": round(math.hypot(t[0] - x0, t[1] - y0), 1),
            "centre": (round(t[0], 1), round(t[1], 1))}


def turn_of(px, R, opening=None):
    """The dial's own turn: where its hour marks sit (mod 30 degrees, from the
    ring's 12-fold pattern), with the window (at 3 o'clock) or upright
    choosing which hour is which. Degrees, counter-clockwise; 0 = upright."""
    n = px.shape[0]
    c = (n - 1) / 2
    g = C._lum(px)
    th = np.linspace(0, 2 * np.pi, 1440, endpoint=False)
    vals = []
    for rr in np.arange(0.6, 0.95, 0.01):
        xs = c + rr * R * np.cos(th)
        ys = c - rr * R * np.sin(th)
        vals.append(ndi.map_coordinates(g, [ys, xs], order=1))
    P = np.asarray(vals)
    # marks differ from the dial, lighter or darker: polarity-free
    P = np.abs(P - np.median(P, axis=1, keepdims=True))
    P = P - P.mean(1, keepdims=True)
    # template match: the ring against itself turned 30 degrees tells nothing
    # about phase, so use the 12th harmonic of the summed ring
    prof = P.sum(0)
    z = np.sum(prof * np.exp(-1j * 12 * th))
    # how much of the ring's pattern repeats every hour: 0.52 to 0.59 on the
    # six SEIJUST loose dials of the 4 Dec sheet, about 0.03 for a ring of noise
    strength = float(abs(z) / (np.abs(prof).sum() + 1e-9))
    ref = opening["ang"] if opening else 0.0  # the 3 o'clock mark near the window
    if strength < TURN_MIN:
        return ref, strength                  # no hour marks to go by
    phase = (-math.degrees(math.atan2(z.imag, z.real)) / 12)  # a mark sits here, mod 30
    k = round((ref - phase) / 30.0)
    return phase + 30 * k, strength


# -------------------------------------------------------------- the watch
def _circle_fit(px, py):
    A = np.c_[2 * px, 2 * py, np.ones(len(px))]
    sol, *_ = np.linalg.lstsq(A, px ** 2 + py ** 2, rcond=None)
    return float(sol[0]), float(sol[1]), math.sqrt(max(1.0, sol[2] + sol[0] ** 2 + sol[1] ** 2))


def pivot(edge, cx, cy, R):
    """The dial's true centre (the hands' pivot): where its hour marks are
    most alike every 30 degrees. Front-on photo, so circles stay circles."""
    rhos = np.linspace(0.6, 0.95, 24) * R
    th = np.linspace(0, 2 * np.pi, 720, endpoint=False)
    ct, st = np.cos(th), np.sin(th)
    best = (-9.0, cx, cy)
    for span, step in ((0.05 * R, max(1.0, 0.01 * R)), (2.0, 0.5), (0.6, 0.15)):
        _, bx, by = best
        for dx in np.arange(-span, span + 1e-9, step):
            for dy in np.arange(-span, span + 1e-9, step):
                X = bx + dx + np.outer(rhos, ct)
                Y = by + dy + np.outer(rhos, st)
                P = ndi.map_coordinates(edge, [Y, X], order=1, mode="nearest")
                s = _sym_score(P)
                if s > best[0]:
                    best = (s, bx + dx, by + dy)
    return best[1], best[2], best[0]
