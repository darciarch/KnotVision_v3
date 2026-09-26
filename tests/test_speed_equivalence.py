"""The fast versions of unmix, unmix_thin_blends, smooth_chroma, the hard
coverage and directional_mean give bit for bit what the plain versions gave
(2026-09-26; the plain versions are kept here as the reference) on a blurred
JPEG render of 1-knot pixel art with 8 yarns, one of them a blend of two."""

import io

import numpy as np
from PIL import Image
from scipy import ndimage

from img2texcelle.cleanup import EIGHT
from img2texcelle.color import rgb_to_lab, smooth_chroma, sq_dist
from img2texcelle.unmix import blend_pairs, unmix, unmix_thin_blends
from img2texcelle.vote import DIRECTIONS, directional_mean, resize_alpha, resize_channels
from realtest.render import render, to_uint8

# grey is the midpoint of blue and cream, so blend_pairs finds it
PALETTE = np.array([(240, 230, 200), (40, 60, 160), (140, 145, 180), (200, 30, 40),
                    (30, 150, 60), (10, 10, 15), (230, 210, 30), (120, 50, 160)], dtype=np.uint8)


def ref_unmix(lab, pal_lab, margin=3.0, reach=0):
    h, w, _ = lab.shape
    k = len(pal_lab)
    px = lab.reshape(-1, 3)
    pairs = [(a, b) for a in range(k) for b in range(a + 1, k)]
    alpha = np.zeros((len(px), k), dtype=np.float32)
    near = None
    if reach > 0:
        nearest = sq_dist(px, pal_lab).argmin(1).reshape(h, w)
        near = [ndimage.maximum_filter(nearest == c, size=2 * reach + 1).ravel()
                for c in range(k)]
    step = 1_000_000
    for s0 in range(0, len(px), step):
        p = px[s0:s0 + step]
        d = np.sqrt(np.maximum(sq_dist(p, pal_lab), 0))
        best_off = d.min(1) - margin
        best_pair = np.full(len(p), -1, dtype=np.int16)
        best_s = np.zeros(len(p), dtype=np.float32)
        for i, (a, b) in enumerate(pairs):
            dv = pal_lab[b] - pal_lab[a]
            s = np.clip((p - pal_lab[a]) @ dv / (dv @ dv), 0, 1)
            off = np.linalg.norm(p - (pal_lab[a] + s[:, None] * dv), axis=1)
            hit = off < best_off
            if near is not None:
                hit &= near[a][s0:s0 + step] & near[b][s0:s0 + step]
            best_off[hit], best_pair[hit], best_s[hit] = off[hit], i, s[hit]
        out = alpha[s0:s0 + step]
        pure = best_pair < 0
        out[np.nonzero(pure)[0], d.argmin(1)[pure]] = 1.0
        for i, (a, b) in enumerate(pairs):
            sel = best_pair == i
            out[sel, a] = 1.0 - best_s[sel]
            out[sel, b] = best_s[sel]
    return alpha.reshape(h, w, k)


def ref_unmix_thin_blends(alpha, lab, palette, pal_lab, reach=7):
    labels = alpha.argmax(-1)
    changed = 0
    for k, pairs in blend_pairs(palette).items():
        mask = labels == k
        wide = ndimage.binary_opening(mask, structure=EIGHT)
        thin = mask & ~wide
        if not thin.any():
            continue
        comp, n = ndimage.label(mask, structure=EIGHT)
        attached = np.zeros(n + 1, dtype=bool)
        attached[np.unique(comp[wide])] = True
        dense = ndimage.uniform_filter(thin.astype(np.float32), size=15) > 0.25
        isolated = thin & ~attached[comp] & ~dense
        best = np.full(labels.shape, np.inf, dtype=np.float32)
        for a, b in pairs:
            near_a = ndimage.maximum_filter(labels == a, size=reach)
            near_b = ndimage.maximum_filter(labels == b, size=reach)
            ok = thin & ((near_a & near_b) | (isolated & (near_a | near_b)))
            if not ok.any():
                continue
            dv = pal_lab[b] - pal_lab[a]
            s = np.clip((lab - pal_lab[a]) @ dv / (dv @ dv), 0, 1)
            off = np.linalg.norm(lab - (pal_lab[a] + s[..., None] * dv), axis=-1)
            hit = ok & (off < best)
            best[hit] = off[hit]
            alpha[hit] = 0.0
            alpha[hit, a] = 1.0 - s[hit]
            alpha[hit, b] = s[hit]
            changed += int(hit.sum())
    return changed


def ref_smooth_chroma(lab, radius=2, sigma_s=1.5, sigma_l=6.0):
    h, w, _ = lab.shape
    r = radius
    light = lab[..., 0]
    lp = np.pad(light, r, mode="edge")
    abp = np.pad(lab[..., 1:], ((r, r), (r, r), (0, 0)), mode="edge")
    acc = np.zeros((h, w, 2), dtype=np.float32)
    wsum = np.zeros((h, w), dtype=np.float32)
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            ln = lp[r + dy:r + dy + h, r + dx:r + dx + w]
            wgt = np.exp(-(dx * dx + dy * dy) / (2 * sigma_s ** 2)
                         - (ln - light) ** 2 / (2 * sigma_l ** 2)).astype(np.float32)
            acc += wgt[..., None] * abp[r + dy:r + dy + h, r + dx:r + dx + w]
            wsum += wgt
    out = lab.copy()
    out[..., 1:] = acc / wsum[..., None]
    return out


def shifted(a, dy, dx):
    r = max(abs(dy), abs(dx))
    p = np.pad(a, r, mode="edge")
    h, w = a.shape
    return p[r + dy:r + dy + h, r + dx:r + dx + w]


def ref_directional_mean(cov, length=9):
    h, w, k = cov.shape
    r = length // 2
    best_var = np.full((h, w), np.inf, dtype=np.float32)
    best = cov.copy()
    ori = np.zeros((h, w), dtype=np.int8)
    for o, (dy, dx) in enumerate(DIRECTIONS):
        m = np.zeros_like(cov)
        m2 = np.zeros_like(cov)
        for i in range(-r, r + 1):
            sh = np.stack([shifted(cov[..., c], i * dy, i * dx) for c in range(k)], -1)
            m += sh
            m2 += sh * sh
        m /= length
        var = (m2 / length - m * m).sum(-1)
        hit = var < best_var
        best_var[hit] = var[hit]
        best[hit] = m[hit]
        ori[hit] = o
    return best, ori


def jpeg_render(nx=80, ny=100, size=(341, 338), seed=0):
    """1-knot dots and lines, short strokes and blocks on a cream field,
    drawn off the knot grid, blurred and saved as a JPEG with 4:2:0 chroma."""
    rng = np.random.default_rng(seed)
    labels = np.zeros((ny, nx), dtype=np.uint8)
    for _ in range(nx * ny // 12):
        x, y, c = rng.integers(nx), rng.integers(ny), rng.integers(1, len(PALETTE))
        kind = rng.integers(4)
        if kind == 0:
            labels[y, x] = c
        elif kind == 1:
            labels[y, x:x + rng.integers(2, 12)] = c
        elif kind == 2:
            labels[y:y + rng.integers(2, 12), x] = c
        else:
            labels[y:y + rng.integers(2, 6), x:x + rng.integers(2, 6)] = c
    img = to_uint8(render(labels, PALETTE, size, shift=(0.3, 0.2), sigma=1.0))
    buf = io.BytesIO()
    Image.fromarray(img).save(buf, "JPEG", quality=85, subsampling=2)
    return np.asarray(Image.open(buf).convert("RGB"))


def test_fast_versions_are_bit_identical():
    lab = rgb_to_lab(jpeg_render())
    pal_lab = rgb_to_lab(PALETTE)

    lab_s = ref_smooth_chroma(lab)
    for rows in (7, 64, 10_000):  # tile borders everywhere, some, none
        assert np.array_equal(smooth_chroma(lab, rows=rows), lab_s), rows

    for reach in (0, 4):
        alpha = ref_unmix(lab_s, pal_lab, reach=reach)
        assert ((alpha > 0) & (alpha < 1)).any()  # the mixes are exercised
        assert np.array_equal(unmix(lab_s, pal_lab, reach=reach), alpha), reach

    a_ref, a_new = alpha.copy(), alpha.copy()
    n_ref = ref_unmix_thin_blends(a_ref, lab_s, PALETTE, pal_lab)
    assert n_ref > 0
    assert unmix_thin_blends(a_new, lab_s, PALETTE, pal_lab) == n_ref
    assert np.array_equal(a_new, a_ref)

    size = (80, 100)
    top = a_ref.argmax(-1)
    onehot = np.stack([(top == c).astype(np.float32) for c in range(len(PALETTE))], -1)
    hard = resize_channels(lambda c: (top == c).astype(np.float32), len(PALETTE),
                           top.shape, size)
    assert np.array_equal(hard, resize_alpha(onehot, size))

    soft = resize_alpha(a_ref, size)
    best, ori = directional_mean(soft)
    ref_best, ref_ori = ref_directional_mean(soft)
    assert np.array_equal(best, ref_best) and np.array_equal(ori, ref_ori)
