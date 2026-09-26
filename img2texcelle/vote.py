"""Coverage vote: from per-pixel coverage fractions to one yarn per knot."""

import math

import numpy as np
from scipy import ndimage

from .symmetry import mirror_average

DIRECTIONS = ((0, 1), (1, 0), (1, 1), (1, -1))  # 0, 90, 45, 135 degrees as (dy, dx)


def area_coeffs(n_out, scale, first, crop, in_size):
    """Exact area weights for the `n_out` knots starting at knot `first` of
    a grid laid over `in_size` source px with `scale` px per knot, as (index
    (n_out, taps) into a crop starting at source px `crop`, weight (n_out,
    taps)). Knot j spans [(first + j) * scale, (first + j + 1) * scale) px,
    clipped to the image, and pixel i ([i, i + 1)) weighs the length it
    shares with the knot over the knot's whole length. The weights come from
    whole-grid positions only, so a crop gives the same weights as the
    whole; unused taps have weight 0 and a valid index."""
    taps = int(math.ceil(scale)) + 2
    j = np.arange(n_out, dtype=np.int64) + first
    a = np.clip(j * scale, 0.0, in_size)
    b = np.clip((j + 1) * scale, 0.0, in_size)
    x = np.floor(a).astype(np.int64)[:, None] + np.arange(taps)[None, :]
    k = np.clip(np.minimum(x + 1.0, b[:, None]) - np.maximum(x.astype(np.float64), a[:, None]),
                0.0, None)
    k /= k.sum(1, keepdims=True)
    idx = np.clip(x - crop, 0, None)
    return idx, k


def _pass(a, idx, k, axis):
    """One resampling pass along `axis` (1 = columns, 0 = rows): double
    accumulation over the taps in ascending order, stored as float32."""
    n_out, taps = idx.shape
    shape = list(a.shape)
    shape[axis] = n_out
    acc = np.zeros(shape, dtype=np.float64)
    for t in range(taps):
        take = np.take(a, np.minimum(idx[:, t], a.shape[axis] - 1), axis=axis)
        wt = k[:, t] if axis == 1 else k[:, t][:, None]
        acc += take * wt
    return acc.astype(np.float32)


def resize_alpha(alpha, size, scale=None, first=(0, 0), crop=(0, 0), in_size=None):
    """Area-average coverage maps (h, w, K) onto knots (W, H) -> (H, W, K).

    Every knot gets the exact area average of the pixels it overlaps, a
    pixel on a knot boundary split by the length inside (bilinear blurred
    2 px lines into their 2 px gaps). PIL's BOX gives every pixel whole to
    the knot holding its centre, which moves the knot boundaries by up to
    half a pixel (12% of a knot's width, 15% of its height at 4.27 x 3.39
    px per knot) and flips the knots near a 50/50 split: on the real
    design's render drawn off the knot grid, fed its true per-pixel
    coverage, it got 693 of 40 000 knots (top-left corner) and 1328 of
    60 000 (centre) wrong, the area average none. A crop of the source
    gives the same values as the whole: `alpha` is the crop starting at
    source px `crop` of a source of `in_size` px, `scale` = (sx, sy)
    source px per knot of the whole grid and `first` = (x, y) the
    whole-grid index of the first knot. Defaults: the whole map onto
    `size`."""
    return resize_channels(lambda c: np.ascontiguousarray(alpha[..., c]), alpha.shape[-1],
                           alpha.shape[:2], size, scale, first, crop, in_size)


def resize_channels(channel, k, shape, size, scale=None, first=(0, 0), crop=(0, 0), in_size=None):
    """`resize_alpha` for `k` maps of `shape` (h, w) made one at a time by
    `channel(c)` (a contiguous 2-D array: `np.take` copies any other input
    for every tap), so the stack of maps never has to exist."""
    h, w = shape
    if scale is None:
        scale = (w / size[0], h / size[1])
    if in_size is None:
        in_size = (w, h)
    ix, kx = area_coeffs(size[0], scale[0], first[0], crop[0], in_size[0])
    iy, ky = area_coeffs(size[1], scale[1], first[1], crop[1], in_size[1])
    out = np.empty((size[1], size[0], k), dtype=np.float32)
    for c in range(k):
        out[..., c] = _pass(_pass(channel(c), ix, kx, 1), iy, ky, 0)
    return out


def directional_mean(cov, length=9):
    """Mean coverage along the orientation in which it varies least, per knot.

    Returns (mean (h, w, K), orientation index into DIRECTIONS). Along a
    straight edge or a thin line the coverage is constant in the direction of
    the edge/line, so that orientation is chosen and its mean describes the
    structure the knot lies on rather than the knot's own noisy value.
    """
    h, w, k = cov.shape
    r = length // 2
    p = np.pad(cov, ((r, r), (r, r), (0, 0)), mode="edge")  # every shift is a view of it
    best_var = np.full((h, w), np.inf, dtype=np.float32)
    best = cov.copy()
    ori = np.zeros((h, w), dtype=np.int8)
    for o, (dy, dx) in enumerate(DIRECTIONS):
        m = np.zeros_like(cov)
        m2 = np.zeros_like(cov)
        for i in range(-r, r + 1):
            sh = p[r + i * dy:r + i * dy + h, r + i * dx:r + i * dx + w]
            m += sh
            m2 += sh * sh
        m /= length
        var = (m2 / length - m * m).sum(-1)
        hit = var < best_var
        best_var[hit] = var[hit]
        best[hit] = m[hit]
        ori[hit] = o
    return best, ori


def straighten_runs(labels, soft, hard, thr=0.6, own=0.85, length=9, min_run=15, count=None):
    """Decide straight, half-covered runs of knots as a whole instead of knot by knot.

    Where a band edge or a thin line straddles a row of knots, every knot on
    that row is covered about half by two colors (`soft` coverage, the area
    fraction). The per-knot argmax is then decided by noise and a perfectly
    straight edge comes out jagged; averaging over a short window does not
    help because the mean itself sits near the tie and flips from segment to
    segment. So knots whose `directional_mean` is undecided (max < `thr`,
    own coverage < `own` so clean dots and strokes are never touched) are
    grouped into runs along their orientation, and each run of at least
    `min_run` knots takes one color: the majority of the source pixel labels
    over the run (`hard` coverage; the soft mean would tie on a line that
    straddles two rows evenly). Short runs (curved edges, small shapes) keep
    their per-knot decision. On the real design min_run 9 costs twice as many
    knots as 15; a source's border band edge becomes one row with either.
    `count` (bool (h, w)) restricts the majority to those knots (the output
    part, not the pad beyond a mirror axis): the part and its mirror make up
    the run in the whole image, so the part alone has the same majority,
    while a pad of any size can tip a near-tie run (a band edge across the
    real design). A run with no counted knot keeps its own majority.
    Returns (knots changed, runs decided).
    """
    d, ori = directional_mean(soft, length)
    amb = (d.max(-1) < thr) & (soft.max(-1) < own)
    changed = 0
    runs = 0
    for o, (dy, dx) in enumerate(DIRECTIONS):
        st = np.zeros((3, 3), dtype=bool)
        st[1, 1] = st[1 + dy, 1 + dx] = st[1 - dy, 1 - dx] = True
        comp, n = ndimage.label(amb & (ori == o), structure=st)
        if n == 0:
            continue
        sizes = np.bincount(comp.ravel())
        ids = np.nonzero(sizes[1:] >= min_run)[0] + 1
        if len(ids) == 0:
            continue
        means = np.stack([ndimage.mean(hard[..., c], comp, ids) for c in range(hard.shape[-1])], -1)
        if count is not None:
            w = count.astype(np.float32)
            num = ndimage.sum(w, comp, ids)
            part = np.stack([ndimage.sum(hard[..., c] * w, comp, ids) for c in range(hard.shape[-1])], -1)
            counted = num > 0
            means[counted] = part[counted] / num[counted, None]
        lut = np.full(n + 1, -1, dtype=np.int16)
        lut[ids] = means.argmax(1)
        new = lut[comp]
        sel = new >= 0
        changed += int((labels[sel] != new[sel]).sum())
        labels[sel] = new[sel].astype(labels.dtype)
        runs += len(ids)
    return changed, runs


def vote_knots(alpha, knot_size, sym_lr, sym_tb, geometry=None, count=None):
    """Label map (H, W) uint8 on the knot grid from source coverage fractions.

    Every knot takes the color covering most of its area ("soft" coverage:
    the per-pixel fractions area-averaged onto the knot; it beats the majority
    of one-hot pixel labels on the real design). Symmetric halves (`sym_lr` /
    `sym_tb`: the grid holds both halves of that axis) are averaged with
    their mirror first. The one-hot majority ("hard") is only used by
    `straighten_runs`. `geometry` = (scale, first, crop, in_size) as in
    `resize_alpha` (the map is a crop of the source), `count` as in
    `straighten_runs`.
    """
    geo = geometry or ()
    n = alpha.shape[-1]
    top = alpha.argmax(-1)
    hard = mirror_average(resize_channels(lambda c: (top == c).astype(np.float32), n,
                                          alpha.shape[:2], knot_size, *geo), sym_lr, sym_tb)
    del top
    soft = mirror_average(resize_alpha(alpha, knot_size, *geo), sym_lr, sym_tb)
    labels = soft.argmax(-1).astype(np.uint8)
    changed, runs = straighten_runs(labels, soft, hard, count=count)
    print(f"straight runs: {runs} half-covered runs decided as a whole, "
          f"{changed} knots changed", flush=True)
    return labels
