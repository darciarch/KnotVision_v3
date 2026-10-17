"""Coverage vote: from per-source-pixel coverage fractions to one yarn per pixel."""

import math

import numpy as np
from scipy import ndimage

from .symmetry import mirror_average

DIRECTIONS = ((0, 1), (1, 0), (1, 1), (1, -1))  # 0, 90, 45, 135 degrees as (dy, dx)


def area_coeffs(n_out, scale, first, crop, in_size):
    """Exact area weights for the `n_out` pixels starting at pixel `first`
    of a grid laid over `in_size` source px with `scale` source px per
    pixel, as (index (n_out, taps) into a crop starting at source px
    `crop`, weight (n_out, taps)). Pixel j spans [(first + j) * scale,
    (first + j + 1) * scale) source px, clipped to the image, and source
    pixel i ([i, i + 1)) weighs the length it shares with the pixel over the
    pixel's whole length. The weights come from whole-grid positions only,
    so a crop gives the same weights as the whole; unused taps have weight
    0 and a valid index."""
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
    """Area-average coverage maps (h, w, K) onto pixels (W, H) -> (H, W, K).

    Every pixel gets the exact area average of the source pixels it
    overlaps, a source pixel on a pixel boundary split by the length inside
    (bilinear blurred 2 source px lines into their 2 source px gaps). PIL's
    BOX gives every source pixel whole to the pixel holding its centre,
    which moves the pixel boundaries by up to half a source pixel (12% of a
    pixel's width, 15% of its height at 4.27 x 3.39 source px per pixel) and
    flips the pixels near a 50/50 split: on the real design's render drawn
    off the pixel grid, fed its true per-source-pixel coverage, it got 693 of
    40 000 pixels (top-left corner) and 1328 of 60 000 (centre) wrong, the
    area average none. A crop of the source gives the same values as the
    whole: `alpha` is the crop starting at source px `crop` of a source of
    `in_size` source px, `scale` = (sx, sy) source px per pixel of the whole
    grid and `first` = (x, y) the whole-grid index of the first pixel.
    Defaults: the whole map onto `size`."""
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
    """Mean coverage along the orientation in which it varies least, per pixel.

    Returns (mean (h, w, K), orientation index into DIRECTIONS). Along a
    straight edge or a thin line the coverage is constant in the direction of
    the edge/line, so that orientation is chosen and its mean describes the
    structure the pixel lies on rather than the pixel's own noisy value.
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
    """Decide straight, half-covered runs of pixels as a whole instead of pixel by pixel.

    Where a band edge or a thin line straddles a row of pixels, every pixel
    on that row is covered about half by two colors (`soft` coverage, the
    area fraction). The per-pixel argmax is then decided by noise and a
    perfectly straight edge comes out jagged; averaging over a short window
    does not help because the mean itself sits near the tie and flips from
    segment to segment. So pixels whose `directional_mean` is undecided (max
    < `thr`, own coverage < `own` so clean dots and strokes are never
    touched) are grouped into runs along their orientation, and each run of
    at least `min_run` pixels takes one color: the majority of the source
    pixel labels over the run (`hard` coverage; the soft mean would tie on a
    line that straddles two rows evenly). Short runs (curved edges, small
    shapes) keep their per-pixel decision. On the real design min_run 9
    costs twice as many pixels as 15; a source's border band edge becomes
    one row with either. `count` (bool (h, w)) restricts the majority to
    those pixels (the output part, not the pad beyond a mirror axis): the
    part and its mirror make up the run in the whole image, so the part
    alone has the same majority, while a pad of any size can tip a near-tie
    run (a band edge across the real design). A run with no counted pixel
    keeps its own majority. Returns (pixels changed, runs decided).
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


def sharpen(cov, amount):
    """`cov` + `amount` * (`cov` - its 3 x 3 mean), per yarn, edges repeated.

    A 1 px line covering 45% of its row of pixels loses the argmax to the
    field around it (55%); against the 3 x 3 mean the line stands out (0.45
    + 0.30 against 0.55 - 0.30). A straight 50/50 edge keeps its decision:
    its two sides change by the same amount. The 3 x 3 sum is written out
    (no running sum as in `ndimage.uniform_filter`), so a crop gives the
    values of the whole grid away from its border."""
    h, w, _ = cov.shape
    p = np.pad(cov, ((1, 1), (1, 1), (0, 0)), mode="edge")
    box = np.zeros_like(cov)
    for dy in range(3):
        for dx in range(3):
            box += p[dy:dy + h, dx:dx + w]
    box /= np.float32(9)
    return cov + np.float32(amount) * (cov - box)


def vote_pixels(alpha, size, sym_lr, sym_tb, geometry=None, count=None, amount=1.0):
    """Label map (H, W) uint8 on the pixel grid of `size` (W, H) from source
    coverage fractions.

    Every pixel takes the color covering most of its area ("soft" coverage:
    the per-source-pixel fractions area-averaged onto the pixel; it beats the
    majority of one-hot source pixel labels on the real design), after
    `sharpen` by `amount` (0 = the plain area vote). Symmetric halves
    (`sym_lr` / `sym_tb`: the grid holds both halves of that axis) are
    averaged with their mirror first. `straighten_runs` works on the plain
    soft coverage and the one-hot majority ("hard"). `geometry` = (scale,
    first, crop, in_size) as in `resize_alpha` (the map is a crop of the
    source), `count` as in `straighten_runs`.
    """
    geo = geometry or ()
    n = alpha.shape[-1]
    top = alpha.argmax(-1)
    hard = mirror_average(resize_channels(lambda c: (top == c).astype(np.float32), n,
                                          alpha.shape[:2], size, *geo), sym_lr, sym_tb)
    del top
    soft = mirror_average(resize_alpha(alpha, size, *geo), sym_lr, sym_tb)
    labels = (sharpen(soft, amount) if amount else soft).argmax(-1).astype(np.uint8)
    changed, runs = straighten_runs(labels, soft, hard, count=count)
    print(f"straight runs: {runs} half-covered runs decided as a whole, "
          f"{changed} px changed", flush=True)
    return labels
