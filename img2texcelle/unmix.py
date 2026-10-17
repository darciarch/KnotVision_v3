"""Coverage unmixing: every source pixel is its nearest yarn, or a mix of two
yarns where it lies on a ramp between them (a blurred edge)."""

import numpy as np

from .vote import DIRECTIONS

RAMP_JUMP = 15.0     # delta E between a ramp pixel's two neighbours, more than this
RAMP_OFF = 0.15      # the pixel's distance from the line between them, under this share of the jump
RAMP_STEPS = (1, 2)  # source px from the pixel to each of its two neighbours


def lab_dist(lab, pal_lab):
    """Delta E (..., K) between Lab pixels and the palette colors, channel by
    channel: a matmul (`color.sq_dist`) gives other last bits for another
    batch size, so a tile would differ from the whole image."""
    light, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    d = np.empty(lab.shape[:-1] + (len(pal_lab),), dtype=np.float32)
    for k in range(len(pal_lab)):
        pl, pa, pb = pal_lab[k]
        d[..., k] = np.sqrt((light - pl) ** 2 + (a - pa) ** 2 + (b - pb) ** 2)
    return d


def ramp_geometry(q, e1, e2):
    """The pixels `q` against the line from their neighbours `e1` to `e2`
    (Lab, same shape (..., 3)): (jump, s, off) = the neighbours' distance,
    the position of the pixel's projection along the line (0 at e1, 1 at e2)
    and the pixel's distance from the line. Written out per channel, so every
    pixel gets the same bits in any array."""
    v0, v1, v2 = (e2[..., c] - e1[..., c] for c in range(3))
    p0, p1, p2 = (q[..., c] - e1[..., c] for c in range(3))
    vv = v0 * v0 + v1 * v1 + v2 * v2
    s = (p0 * v0 + p1 * v1 + p2 * v2) / np.maximum(vv, np.float32(1e-6))
    o0, o1, o2 = p0 - s * v0, p1 - s * v1, p2 - s * v2
    return np.sqrt(vv), s, np.sqrt(o0 * o0 + o1 * o1 + o2 * o2)


def segment(q, pa, pb):
    """(s, off) of the points `q` against the segments from `pa` to `pb` (all
    (n, 3) Lab): the position of the closest point of the segment (0 at pa,
    1 at pb) and the distance to it."""
    v = [pb[:, c] - pa[:, c] for c in range(3)]
    p = [q[:, c] - pa[:, c] for c in range(3)]
    vv = v[0] * v[0] + v[1] * v[1] + v[2] * v[2]
    s = np.clip((p[0] * v[0] + p[1] * v[1] + p[2] * v[2]) / np.maximum(vv, np.float32(1e-6)), 0, 1)
    o = [q[:, c] - (pa[:, c] + s * v[c]) for c in range(3)]
    return s, np.sqrt(o[0] * o[0] + o[1] * o[1] + o[2] * o[2])


def tiles(lab, rows=256, r=max(RAMP_STEPS)):
    """(y0, y1, ext) for row tiles of `lab` (h, w, ...): rows y0..y1 with `r`
    rows above and below and `r` columns on both sides, the image's own
    edge rows and columns repeated where the image ends. `ext[r + dy, r + dx]`
    is then the neighbour (dy, dx) of the tile's first pixel, as in the whole
    image, so a tile gives what the whole image gives."""
    h = lab.shape[0]
    pad = ((0, 0), (r, r)) + ((0, 0),) * (lab.ndim - 2)
    for y0 in range(0, h, rows):
        y1 = min(y0 + rows, h)
        ys = np.clip(np.arange(y0 - r, y1 + r), 0, h - 1)
        yield y0, y1, np.pad(lab[ys], pad, mode="edge")


def neighbour(ext, oy, ox, shape, r=max(RAMP_STEPS)):
    """The view of `ext` (from `tiles`) holding every tile pixel's neighbour
    (oy, ox); `shape` = the tile's (rows, columns)."""
    return ext[r + oy:r + oy + shape[0], r + ox:r + ox + shape[1]]


def unmix(lab, pal_lab, margin=3.0, rows=256):
    """Coverage fractions (h, w, K) of the palette colors for every source pixel.

    A pixel is its nearest yarn, unless it lies on a ramp between two
    different yarns: its two opposite neighbours at 1 or 2 px (in one of the
    4 `vote.DIRECTIONS`) have different nearest yarns, are more than
    RAMP_JUMP apart, and the pixel lies between them (0 < s < 1) within
    RAMP_OFF of the jump from the line joining them (the largest jump wins).
    Such a pixel is a mix of those two yarns when the palette segment between
    them passes closer to it than the nearest yarn by more than `margin`
    delta E; the position along the segment gives the fractions.

    Gemini images do not hold the yarn colors exactly (17 delta E off on
    average), so a mix of any two yarns explained flat middle tones: blue
    leaves became navy + light blue. Only a pixel between two different
    colors can be a blend. Runs on tiles of `rows` rows (`tiles`): the
    distances never exist for the whole image, and every tile gives the
    values of the whole image.
    """
    h, w, _ = lab.shape
    k = len(pal_lab)
    alpha = np.zeros((h, w, k), dtype=np.float32)
    for y0, y1, ext in tiles(lab, rows):
        shape = (y1 - y0, w)
        d = lab_dist(ext, pal_lab)
        nearest = d.argmin(-1)
        own = neighbour(nearest, 0, 0, shape)
        dmin = neighbour(d, 0, 0, shape).min(-1)
        del d
        q = neighbour(ext, 0, 0, shape)
        best_jump = np.zeros(shape, dtype=np.float32)
        best_a = np.zeros(shape, dtype=np.intp)
        best_b = np.zeros(shape, dtype=np.intp)
        for dy, dx in DIRECTIONS:
            for st in RAMP_STEPS:
                jump, s, off = ramp_geometry(q, neighbour(ext, -dy * st, -dx * st, shape),
                                             neighbour(ext, dy * st, dx * st, shape))
                a = neighbour(nearest, -dy * st, -dx * st, shape)
                b = neighbour(nearest, dy * st, dx * st, shape)
                ok = ((jump > RAMP_JUMP) & (s > 0) & (s < 1) & (off < RAMP_OFF * jump)
                      & (a != b) & (jump > best_jump))
                best_jump[ok], best_a[ok], best_b[ok] = jump[ok], a[ok], b[ok]
        out = alpha[y0:y1]
        ys, xs = np.nonzero(best_jump > 0)
        a, b = best_a[ys, xs], best_b[ys, xs]
        s, off = segment(q[ys, xs], pal_lab[a], pal_lab[b])
        mix = off < dmin[ys, xs] - margin
        my, mx = ys[mix], xs[mix]
        pure = np.ones(shape, dtype=bool)
        pure[my, mx] = False
        py, px = np.nonzero(pure)
        out[py, px, own[pure]] = 1.0
        out[my, mx, a[mix]] = 1.0 - s[mix]
        out[my, mx, b[mix]] = s[mix]
    return alpha


def edge_blends(lab, rows=256):
    """True where a source pixel looks like a blend of its two neighbours
    (the ramp test of `unmix` without yarns: for some direction and step
    the neighbours are more than RAMP_JUMP apart and the pixel lies between
    them, 0.15 < s < 0.85, within RAMP_OFF of the jump from their line). The
    inside of a thin line is not a blend (its neighbours on both sides are
    the same color), so its color still counts for the auto palette."""
    h, w, _ = lab.shape
    out = np.zeros((h, w), dtype=bool)
    for y0, y1, ext in tiles(lab, rows):
        shape = (y1 - y0, w)
        q = neighbour(ext, 0, 0, shape)
        hit = out[y0:y1]
        for dy, dx in DIRECTIONS:
            for st in RAMP_STEPS:
                jump, s, off = ramp_geometry(q, neighbour(ext, -dy * st, -dx * st, shape),
                                             neighbour(ext, dy * st, dx * st, shape))
                hit |= (jump > RAMP_JUMP) & (s > 0.15) & (s < 0.85) & (off < RAMP_OFF * jump)
    return out
