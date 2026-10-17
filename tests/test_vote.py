"""vote.resize_alpha: the exact area average of the source pixels over every
pixel of the grid (the real design render's own weights), and a crop of the
source gives the same pixels as the whole; vote.sharpen keeps thin lines and
straight edges."""

import math

import numpy as np
import pytest

from img2texcelle.vote import resize_alpha, sharpen, vote_pixels
from realtest.render import draw, overlap, readback


def area_mean(a, size):
    """The reference: every pixel the area-weighted mean of the source
    pixels it covers, with `realtest.render`'s overlap matrices."""
    h, w = a.shape[:2]
    rx, ry = readback(overlap(size[0], w)), readback(overlap(size[1], h))
    return np.stack([draw(a[..., c].astype(np.float64), rx, ry) for c in range(a.shape[-1])], -1)


def test_resize_alpha_is_the_area_mean_and_crop_independent():
    rng = np.random.default_rng(1)
    # 5082 source rows onto 1500 pixels: a pixel boundary falls on a half
    # source pixel every 250 rows (the real design's render), the exact-tie case
    for (w, h, pw, ph) in ((200, 5082, 47, 1500), (3388, 120, 794, 30), (400, 600, 79, 150)):
        a = rng.random((h, w, 2)).astype(np.float32)
        a[..., 1] = a[..., 0] > 0.5  # a binary coverage map ties exactly
        whole = resize_alpha(a, (pw, ph))
        assert np.allclose(whole, area_mean(a, (pw, ph)), rtol=0, atol=1e-6)
        sx, sy = w / pw, h / ph
        for (kx0, kx1, ky0, ky1) in ((0, pw - pw // 2 + 20, 0, ph - ph // 2 + 20),
                                     (pw // 2 - 20, pw, ph // 2 - 20, ph), (pw // 10, pw // 5, ph // 6, ph // 2)):
            kx0, kx1, ky0, ky1 = max(kx0, 0), min(kx1, pw), max(ky0, 0), min(ky1, ph)
            X0, Y0 = math.floor(kx0 * sx), math.floor(ky0 * sy)
            X1, Y1 = min(math.ceil(kx1 * sx), w), min(math.ceil(ky1 * sy), h)
            part = resize_alpha(np.ascontiguousarray(a[Y0:Y1, X0:X1]), (kx1 - kx0, ky1 - ky0),
                                (sx, sy), (kx0, ky0), (X0, Y0), (w, h))
            assert np.array_equal(part, whole[ky0:ky1, kx0:kx1]), (w, h, kx0, kx1, ky0, ky1)


def test_boundary_inside_a_pixel_is_weighed_by_its_area():
    """169 source px onto 50 pixels: 1 pixel = 3.38 source px, pixel 0 =
    [0, 3.38) source px. Yarn A covers [0, 1.6) source px (source pixel 1
    is 0.6 A), B the rest; constant along y. Pixel 0 holds 1.6 / 3.38 =
    0.473 A and takes B. A source-pixel-centre BOX counts source pixels 0,
    1, 2 (centres inside the pixel) equally, (1 + 0.6 + 0) / 3 = 0.533, and
    would give A; the two differ for a boundary between 1.5 and 1.69 source
    px."""
    a = np.zeros((4, 169, 2), dtype=np.float32)
    a[:, 0, 0] = 1.0
    a[:, 1, 0] = 0.6
    a[..., 1] = 1.0 - a[..., 0]
    out = resize_alpha(a, (50, 2))
    assert np.isclose(out[0, 0, 0], 1.6 / 3.38)
    assert out[0, 0].argmax() == 1


def test_sharpen_keeps_a_thin_line():
    """A 1 px line covering 45% of its row of pixels (9 px long: runs of 15
    are left to straighten_runs) stays with the sharpening and is lost to
    the field without it; the field around it stays."""
    alpha = np.zeros((21, 30, 2), dtype=np.float32)
    alpha[..., 0] = 1.0
    alpha[10, 10:19] = (0.55, 0.45)
    for amount, line in ((1.0, 1), (0.0, 0)):
        labels = vote_pixels(alpha, (30, 21), False, False, amount=amount)
        assert (labels[10, 10:19] == line).all(), amount
        labels[10, 10:19] = 0
        assert not labels.any()


@pytest.mark.parametrize("a", [0.5, 0.45, 0.55, 0.3, 0.7])
def test_sharpen_keeps_the_decision_on_a_straight_edge(a):
    """A straight band edge covering a of its row with the upper yarn: the
    sharpened scores differ by (2a - 1)(1 + 2/3), the sign of the plain
    difference, so every pixel keeps its plain decision."""
    for w in (9, 30):  # a short edge, and one straighten_runs decides as a whole
        cov = np.zeros((21, w, 2), dtype=np.float32)
        cov[:10, :, 0] = 1.0
        cov[10] = (a, 1 - a)
        cov[11:, :, 1] = 1.0
        assert np.array_equal(sharpen(cov, 1.0).argmax(-1), cov.argmax(-1))
        assert np.array_equal(vote_pixels(cov, (w, 21), False, False, amount=1.0),
                              vote_pixels(cov, (w, 21), False, False, amount=0.0))
