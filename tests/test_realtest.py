"""realtest: the render of a real design and the comparison with it. The
real designs (data/, not in git) are used when they exist."""

import os

import numpy as np
import pytest
from PIL import Image

from img2texcelle.grid import compute_pixels
from realtest.compare import compare
from realtest.render import (RENDER_DIR, Design, carpet_cm, design_paths, ideal_answer,
                             image_size, read_design, render)

REAL = design_paths()


def pixel_art(nx, ny, colors, seed=0):
    """Random 1-knot dots, 1-knot lines and blocks on a field: 1-based indices."""
    rng = np.random.default_rng(seed)
    labels = np.ones((ny, nx), dtype=np.uint8)
    for _ in range(nx * ny // 20):
        x, y = rng.integers(nx), rng.integers(ny)
        c = rng.integers(1, colors + 1)
        kind = rng.integers(4)
        if kind == 0:
            labels[y, x] = c
        elif kind == 1:
            labels[y, x:x + rng.integers(2, 12)] = c
        elif kind == 2:
            labels[y:y + rng.integers(2, 12), x] = c
        else:
            labels[y:y + rng.integers(2, 6), x:x + rng.integers(2, 6)] = c
    return labels


def test_carpet_cm_gives_the_grid_back():
    for nx, ny, reed, density in [(793, 1501, 397, 500), (319, 375, 320, 375), (1, 1, 7, 9)]:
        assert compute_pixels(*carpet_cm(nx, ny, reed, density), reed, density)[:2] == (nx, ny)
    rng = np.random.default_rng(1)
    for _ in range(2000):
        nx, ny = (int(v) for v in rng.integers(1, 4000, 2))
        reed, density = (int(v) for v in rng.integers(20, 2000, 2))
        assert compute_pixels(*carpet_cm(nx, ny, reed, density), reed, density)[:2] == (nx, ny)
    for path in REAL:
        d = read_design(path)
        assert compute_pixels(*d.carpet_cm, d.reed, d.density)[:2] == d.grid


def test_pixel_on_a_knot_boundary_mixes_both_colors():
    palette = np.zeros((256, 3), dtype=np.uint8)
    palette[1], palette[2] = (0, 0, 0), (200, 100, 50)
    img = render(np.array([[1, 2]], dtype=np.uint8), palette, (5, 1))  # 2.5 px per knot
    assert np.allclose(img[0, :2], 0) and np.allclose(img[0, 3:], (200, 100, 50))
    assert np.allclose(img[0, 2], (100, 50, 25))  # half of each
    img = render(np.array([[1], [2]], dtype=np.uint8), palette, (1, 3))  # 1.5 px per knot
    assert np.allclose(img[1, 0], (100, 50, 25))


def test_shift_fills_the_uncovered_edge_with_the_edge_knot():
    palette = np.zeros((256, 3), dtype=np.uint8)
    palette[1:4] = [(0, 0, 0), (90, 90, 90), (255, 255, 255)]
    # 3 knots over 13 px (4.33 px per knot) shifted back by 0.3 knot: the last
    # knot spans 7.37..11.7 px and the uncovered 11.7..13 px takes its color
    img = render(np.array([[1, 2, 3]], dtype=np.uint8), palette, (13, 1), shift=(0.3, 0.0))
    assert np.allclose(img[0, 8:], 255)
    # the first knot spans -1.3..3.03 px, cut at 0: pixel 3 is 1/30 of it
    assert np.allclose(img[0, :3], 0) and np.allclose(img[0, 3], 90 * (1 - 1 / 30))
    img = render(np.array([[1], [2], [3]], dtype=np.uint8), palette, (1, 13), shift=(0.0, 0.2))
    assert np.allclose(img[10:, 0], 255)
    assert np.allclose(render(np.array([[3]], dtype=np.uint8), palette, (4, 4), (0.3, 0.2)), 255)


@pytest.mark.parametrize("scale", [(4.26, 3.38), (12.96, 11.06), (3.0, 3.0)])
def test_aligned_ideal_answer_is_the_design(scale):
    labels = pixel_art(60, 70, 6)
    size = (round(60 * scale[0]), round(70 * scale[1]))
    used = np.unique(labels)
    assert np.array_equal(ideal_answer(labels, used, size), labels)
    # a blur changes it (a lone knot keeps less than half at 003's scale)
    if scale == (4.26, 3.38):
        blurred = ideal_answer(labels, used, size, (0.3, 0.2), 1.0)
        assert not np.array_equal(blurred, labels)


@pytest.mark.parametrize("path", REAL)
def test_aligned_ideal_render_is_the_design(path):
    d = read_design(path)
    ideal = os.path.join(RENDER_DIR, f"{d.name}_aligned_ideal.png")
    if not os.path.exists(ideal):
        pytest.skip("run python -m realtest.render first")
    assert np.array_equal(np.asarray(Image.open(ideal)), d.labels)
    assert Image.open(os.path.join(RENDER_DIR, f"{d.name}_aligned.png")).size == image_size(*d.carpet_cm)


def self_compare(design):
    for mode in ("auto", "none"):
        for variant in ("aligned", "shifted"):
            res, kind, _ = compare(design.labels, design.labels, design.palette, design.used, 4,
                                   mode, variant, ideal=design.labels, regions=design.labels)
            assert res["E"] == 0 and res["wrong"] == 0 and not kind.any()
            assert all(lost == 0 for lost, _ in res["lost_components"].values())
            assert res.get("E_p", 0) == 0 and res.get("unexpected", 0) == 0
            assert res["confused"] == []


def test_design_against_itself_has_no_errors():
    labels = pixel_art(50, 40, 5, seed=3)
    palette = np.zeros((256, 3), dtype=np.uint8)
    palette[1:6] = [(81, 10, 21), (254, 247, 212), (213, 165, 86), (52, 29, 14), (97, 64, 39)]
    self_compare(Design("synthetic", labels, palette, np.unique(labels), 397, 500))
    for path in REAL:
        self_compare(read_design(path))
