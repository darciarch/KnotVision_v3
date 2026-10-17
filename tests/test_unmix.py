"""unmix: every source pixel is its nearest yarn, a mix of two only on a ramp
between them (musa2's yarns: navy, cream, mid blue, light blue)."""

import numpy as np
from scipy import ndimage

from img2texcelle.color import parse_palette, rgb_to_lab
from img2texcelle.unmix import lab_dist, segment, unmix

PALETTE = parse_palette("#0F1E36,#FAF6EB,#346494,#AEC6D1")
NAVY, CREAM, MID, LIGHT = range(4)
# 40% of the way from navy to light blue in Lab: on their segment, 17.5 delta E
# from mid blue (a Gemini middle tone: the leaves of musa2)
TONE = (75, 91, 112)


def image():
    """Cream with a wide patch of TONE, a 5 px strip of TONE between navy
    and light blue, a navy part with a 1 px mid blue line; blurred."""
    img = np.zeros((60, 120, 3), dtype=np.float64)
    img[:] = PALETTE[CREAM]
    img[10:30, 10:30] = TONE
    img[35:55, 5:15] = PALETTE[NAVY]
    img[35:55, 15:20] = TONE
    img[35:55, 20:30] = PALETTE[LIGHT]
    img[:, 60:] = PALETTE[NAVY]     # a navy/cream edge at x = 60
    img[10:50, 90] = PALETTE[MID]   # a 1 px line in the navy
    img = np.stack([ndimage.gaussian_filter(img[..., c], 0.7, mode="nearest") for c in range(3)], -1)
    return rgb_to_lab(np.clip(np.round(img), 0, 255).astype(np.uint8))


def test_the_tone_lies_on_the_navy_light_blue_segment():
    pal_lab = rgb_to_lab(PALETTE)
    q = rgb_to_lab(np.array([TONE], dtype=np.uint8))
    _, off = segment(q, pal_lab[[NAVY]], pal_lab[[LIGHT]])
    d = lab_dist(q, pal_lab)[0]
    assert off[0] < 1 and d.argmin() == MID and d[MID] > 15


def test_flat_middle_tone_stays_the_nearest_yarn():
    """Any two yarns whose segment passes the pixel used to explain it as
    their mix (navy + light blue); off a ramp it is the nearest yarn."""
    a = unmix(image(), rgb_to_lab(PALETTE))
    assert (a[14:26, 14:26, MID] == 1).all()   # the wide patch
    assert (a[37:53, 17, MID] == 1).all()      # the middle of the strip


def test_blurred_edge_splits_into_its_two_yarns():
    a = unmix(image(), rgb_to_lab(PALETTE))
    edge = a[:, 56:65]
    assert ((edge > 0) & (edge < 1)).any(-1).sum() >= 60  # the ramp pixels are mixes
    assert np.allclose(edge[..., NAVY] + edge[..., CREAM], 1)  # never a third yarn


def test_thin_line_keeps_its_own_yarn():
    a = unmix(image(), rgb_to_lab(PALETTE))
    assert (a[12:48, 90, MID] == 1).all()
