"""Yarn colors: --palette as text or as a file, and the auto palette."""

import io

import numpy as np
import pytest
from PIL import Image
from scipy import ndimage

from img2texcelle.cli import build_parser, make_options
from img2texcelle.color import (auto_palette, parse_palette, read_palette, read_palette_txt,
                                rgb_to_lab, smooth_chroma)
from img2texcelle.output import write_palette_txt
from img2texcelle.unmix import edge_blends, lab_dist

COLORS = np.array([(81, 10, 21), (254, 247, 212), (213, 165, 86)], dtype=np.uint8)


def test_palette_file_in_both_forms(tmp_path):
    txt = tmp_path / "x_palette.txt"
    write_palette_txt(COLORS, str(txt))
    assert np.array_equal(read_palette_txt(str(txt)), COLORS)
    plain = tmp_path / "plain.txt"
    plain.write_text("#510a15\n#FEF7D4\nd5a556\n")
    assert np.array_equal(read_palette_txt(str(plain)), COLORS)
    # --palette takes a file or the colors themselves
    assert np.array_equal(read_palette(str(plain)), COLORS)
    assert np.array_equal(read_palette("#510A15,#FEF7D4,#D5A556"), COLORS)
    p = build_parser()
    a = p.parse_args(["x.jpg", "--width", "20", "--height", "30", "--reed", "40", "--density", "50",
                      "--palette", str(txt)])
    assert np.array_equal(make_options(p, a).palette, COLORS)


@pytest.mark.parametrize("text, line", [
    ("#510A15\n\n#FEF7D4\n", 2),                       # an empty line
    ("#510A15\n#FEF7D\n", 2),                          # 5 hex digits
    ("#510A15\n#GEF7D4\n", 2),                         # not hex
    ("1\t81\t10\t21\t#510A15\n2\t254\t247\t212\t#FEF7D5\n", 2),  # RGB and hex disagree
    ("1\t81\t10\t21\n", 1),                            # a field missing
    ("1\t300\t10\t21\t#510A15\n", 1),                  # out of range
])
def test_broken_palette_line_is_an_error(tmp_path, text, line):
    path = tmp_path / "bad.txt"
    path.write_text(text)
    with pytest.raises(ValueError, match=f"line {line}:"):
        read_palette_txt(str(path))


def test_empty_palette_file_and_bad_text_are_errors(tmp_path, capsys):
    path = tmp_path / "empty.txt"
    path.write_text("")
    with pytest.raises(ValueError, match="no yarn colors"):
        read_palette_txt(str(path))
    p = build_parser()
    a = p.parse_args(["x.jpg", "--width", "20", "--height", "30", "--reed", "40", "--density", "50",
                      "--palette", "nofile.txt"])
    with pytest.raises(SystemExit):
        make_options(p, a)
    assert "--palette: bad palette color: 'nofile.txt'" in capsys.readouterr().err


def jpeg_of(colors, labels, sigma=0.7, quality=90):
    """The label map drawn in `colors`, blurred, saved as a JPEG (4:4:4: 4:2:0
    chroma moves a 3 px line's color 17 delta E, the palette then holds
    that color) -> (rgb, smoothed Lab)."""
    pal = parse_palette(colors)
    img = pal[labels].astype(np.float64)
    img = np.stack([ndimage.gaussian_filter(img[..., c], sigma, mode="nearest") for c in range(3)], -1)
    buf = io.BytesIO()
    Image.fromarray(np.clip(np.round(img), 0, 255).astype(np.uint8)).save(
        buf, "JPEG", quality=quality, subsampling=0)
    rgb = np.asarray(Image.open(buf).convert("RGB"))
    return rgb, smooth_chroma(rgb_to_lab(rgb))


def test_auto_palette_finds_small_motif_and_line_colors():
    """A 71% field, 25% bands, a motif color on 1% and 3 px lines (one pixel
    of the grid at 4 source px per pixel) on 2.6%: every color gets a yarn.
    Counting flat pixels (before 2026-10-17) the line color was lost (57.6
    delta E to the nearest of 3 colors)."""
    colors = "#560614,#F5E7CD,#3A5A9A,#4E8A3C"
    labels = np.zeros((300, 300), dtype=np.uint8)
    labels[:40] = labels[-35:] = 1
    for y in (80, 150, 220):
        labels[y:y + 3, 20:280] = 3
    for y0, x0 in ((100, 100), (190, 190), (100, 190), (190, 100)):
        labels[y0:y0 + 15, x0:x0 + 15] = 2
    rgb, lab = jpeg_of(colors, labels)
    palette, shares = auto_palette(rgb, lab, ~edge_blends(lab), 8, 6.0)
    assert len(palette) <= 8 and np.isclose(shares.sum(), 1) and (np.diff(shares) <= 0).all()
    d = lab_dist(rgb_to_lab(parse_palette(colors)), rgb_to_lab(palette))
    assert (d.min(1) < 3).all(), d.min(1)
    assert d[0].argmin() == 0 and d[1].argmin() == 1  # sorted by share: the field first


def test_auto_palette_merges_to_the_colors_there_are():
    labels = np.zeros((300, 300), dtype=np.uint8)
    labels[:, 100:200] = 1
    labels[100:200, 120:180] = 2
    colors = "#560614,#F5E7CD,#3A5A9A"
    rgb, lab = jpeg_of(colors, labels)
    palette, _ = auto_palette(rgb, lab, ~edge_blends(lab), 8, 6.0)
    assert len(palette) == 3
    assert (lab_dist(rgb_to_lab(parse_palette(colors)), rgb_to_lab(palette)).min(1) < 2).all()
    # more colors asked than the image has color cubes: as many as there are
    flat = np.zeros((40, 40, 3), dtype=np.uint8)
    flat[:, 20:] = (200, 30, 40)
    palette, shares = auto_palette(flat, rgb_to_lab(flat), np.ones((40, 40), dtype=bool), 8, 6.0)
    assert sorted(palette.tolist()) == [[0, 0, 0], [200, 30, 40]] and shares.tolist() == [0.5, 0.5]
