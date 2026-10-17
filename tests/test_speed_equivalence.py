"""The tiled and fast versions of unmix (the ramp-gated unmix), edge_blends,
smooth_chroma, the hard coverage and directional_mean give bit for bit what
the plain versions give (kept here as the reference: unmix and edge_blends
as of 2026-10-17, the others as of 2026-09-26) on a blurred JPEG render of
1 px pixel art with 8 yarns, one of them between two others."""

import io

import numpy as np
from PIL import Image

from img2texcelle.color import rgb_to_lab, smooth_chroma
from img2texcelle.unmix import edge_blends, unmix
from img2texcelle.vote import DIRECTIONS, directional_mean, resize_alpha, resize_channels
from realtest.render import render, to_uint8

# grey lies between blue and cream: a blurred blue/cream edge passes through it
PALETTE = np.array([(240, 230, 200), (40, 60, 160), (140, 145, 180), (200, 30, 40),
                    (30, 150, 60), (10, 10, 15), (230, 210, 30), (120, 50, 160)], dtype=np.uint8)


def at(a, dy, dx):
    """a[y + dy, x + dx] for every pixel, edges repeated."""
    h, w = a.shape[:2]
    return a[np.clip(np.arange(h) + dy, 0, h - 1)][:, np.clip(np.arange(w) + dx, 0, w - 1)]


def ref_geometry(q, e1, e2):
    v = [e2[..., c] - e1[..., c] for c in range(3)]
    p = [q[..., c] - e1[..., c] for c in range(3)]
    vv = v[0] * v[0] + v[1] * v[1] + v[2] * v[2]
    s = (p[0] * v[0] + p[1] * v[1] + p[2] * v[2]) / np.maximum(vv, np.float32(1e-6))
    o = [p[c] - s * v[c] for c in range(3)]
    return np.sqrt(vv), s, np.sqrt(o[0] * o[0] + o[1] * o[1] + o[2] * o[2])


def ref_gated_unmix(lab, pal_lab, margin=3.0, steps=(1, 2), min_jump=15.0, max_off=0.15):
    """The nearest yarn, except on a ramp between two different yarns
    (opposite neighbours at 1 or 2 px with different nearest yarns, the
    pixel between them): there the two-yarn mix of those yarns wins when it
    is closer than the nearest yarn by `margin`. The whole image at once."""
    h, w, _ = lab.shape
    k = len(pal_lab)
    d = np.stack([np.sqrt((lab[..., 0] - p[0]) ** 2 + (lab[..., 1] - p[1]) ** 2
                          + (lab[..., 2] - p[2]) ** 2) for p in pal_lab], -1)
    nearest, dmin = d.argmin(-1), d.min(-1)
    best_jump = np.zeros((h, w), dtype=np.float32)
    best_a = np.zeros((h, w), dtype=np.intp)
    best_b = np.zeros((h, w), dtype=np.intp)
    for dy, dx in DIRECTIONS:
        for st in steps:
            jump, s, off = ref_geometry(lab, at(lab, -dy * st, -dx * st), at(lab, dy * st, dx * st))
            a, b = at(nearest, -dy * st, -dx * st), at(nearest, dy * st, dx * st)
            ok = ((jump > min_jump) & (s > 0) & (s < 1) & (off < max_off * jump) & (a != b)
                  & (jump > best_jump))
            best_jump[ok], best_a[ok], best_b[ok] = jump[ok], a[ok], b[ok]
    ys, xs = np.nonzero(best_jump > 0)
    a, b = best_a[ys, xs], best_b[ys, xs]
    q, pa, pb = lab[ys, xs], pal_lab[a], pal_lab[b]
    v = [pb[:, c] - pa[:, c] for c in range(3)]
    p = [q[:, c] - pa[:, c] for c in range(3)]
    vv = v[0] * v[0] + v[1] * v[1] + v[2] * v[2]
    s = np.clip((p[0] * v[0] + p[1] * v[1] + p[2] * v[2]) / np.maximum(vv, np.float32(1e-6)), 0, 1)
    o = [q[:, c] - (pa[:, c] + s * v[c]) for c in range(3)]
    mix = np.sqrt(o[0] * o[0] + o[1] * o[1] + o[2] * o[2]) < dmin[ys, xs] - margin
    alpha = np.zeros((h, w, k), dtype=np.float32)
    pure = np.ones((h, w), dtype=bool)
    pure[ys[mix], xs[mix]] = False
    py, px = np.nonzero(pure)
    alpha[py, px, nearest[pure]] = 1.0
    alpha[ys[mix], xs[mix], a[mix]] = 1.0 - s[mix]
    alpha[ys[mix], xs[mix], b[mix]] = s[mix]
    return alpha


def ref_edge_blends(lab, steps=(1, 2), min_jump=15.0, max_off=0.15):
    out = np.zeros(lab.shape[:2], dtype=bool)
    for dy, dx in DIRECTIONS:
        for st in steps:
            jump, s, off = ref_geometry(lab, at(lab, -dy * st, -dx * st), at(lab, dy * st, dx * st))
            out |= (jump > min_jump) & (s > 0.15) & (s < 0.85) & (off < max_off * jump)
    return out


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
    """1 px dots and lines, short strokes and blocks on a cream field,
    drawn off the pixel grid, blurred and saved as a JPEG with 4:2:0 chroma."""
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

    alpha = ref_gated_unmix(lab_s, pal_lab)
    mixed = ((alpha > 0) & (alpha < 1)).any(-1)
    assert mixed.any() and (alpha == 1).any(-1).any()  # mixes and pure pixels
    # rows 0 and 6 of the 7-row tiles: their ramps reach across a tile border
    assert mixed[np.isin(np.arange(len(mixed)) % 7, (0, 6))].any()
    blends = ref_edge_blends(lab_s)
    assert blends.any() and not blends.all()
    for rows in (7, 64, 10_000):
        assert np.array_equal(unmix(lab_s, pal_lab, rows=rows), alpha), rows
        assert np.array_equal(edge_blends(lab_s, rows=rows), blends), rows

    size = (80, 100)
    top = alpha.argmax(-1)
    onehot = np.stack([(top == c).astype(np.float32) for c in range(len(PALETTE))], -1)
    hard = resize_channels(lambda c: (top == c).astype(np.float32), len(PALETTE),
                           top.shape, size)
    assert np.array_equal(hard, resize_alpha(onehot, size))

    soft = resize_alpha(alpha, size)
    best, ori = directional_mean(soft)
    ref_best, ref_ori = ref_directional_mean(soft)
    assert np.array_equal(best, ref_best) and np.array_equal(ori, ref_ori)
