"""Command line: python -m img2texcelle design.jpg --width 200 --height 300 --reed 40 --density 50"""

import argparse

from .color import read_palette
from .options import Options
from .output import FORMATS
from .pipeline import convert
from .symmetry import PIECES
from .workspace import discard_run, finish_run, prepare_run


def build_parser():
    p = argparse.ArgumentParser(
        prog="img2texcelle",
        description="Convert a flat carpet design image into a Texcelle indexed BMP/TIFF "
                    "(one palette entry per yarn). The image is moved into data/<name>/ and "
                    "the outputs are written next to it.")
    p.add_argument("src", help="design image (jpg/png): square pixels, flat colors, aspect "
                               "ratio near the carpet's (see --stretch), more source pixels "
                               "than the grid has pixels in both directions")
    p.add_argument("--format", choices=sorted(FORMATS), default="bmp",
                   help="output format: bmp or tiff, both 8-bit indexed and uncompressed "
                        "(default bmp)")
    p.add_argument("--width", type=float, required=True, help="carpet width cm")
    p.add_argument("--height", type=float, required=True, help="carpet height cm")
    p.add_argument("--stretch", action="store_true",
                   help="fit the design into the given cm size by stretching it (up to 10%%). "
                        "Without it nothing is stretched: --width is kept and the height "
                        "follows the image ratio (the pixel grid grows with it; more than "
                        "10%% off --height is an error)")
    p.add_argument("--reed", type=float, required=True,
                   help="tarak: points per 10 cm across (e.g. 40)")
    p.add_argument("--density", type=float, required=True,
                   help="atkı: rows per 10 cm along (e.g. 50)")
    p.add_argument("--colors", type=int, default=8,
                   help="the yarns come from the image (the way for Gemini images): up to "
                        "this many, near-identical colors merged (default 8); the palette text "
                        "file can be edited and given back with --palette")
    p.add_argument("--palette", default=None,
                   help='fixed yarn colors when they are known, e.g. "#F9F6E8,#5D757C,#6A5C4E", '
                        'or a file: a <name>_palette.txt or one #RRGGBB per line (overrides '
                        '--colors)')
    p.add_argument("--merge", type=float, default=6.0,
                   help="merge auto colors closer than this delta E (default 6)")
    p.add_argument("--min-area", type=int, default=2,
                   help="areas smaller than this many pixels take the surrounding color "
                        "(0 / 1 = off; default 2: single pixels)")
    p.add_argument("--sharpen", type=float, default=1.0,
                   help="sharpen the coverage against its 3x3 mean before every pixel takes "
                        "its yarn, so 1 px lines and small motifs under half a pixel stay "
                        "(0 = plain area vote; default 1)")
    p.add_argument("--symmetry", choices=["auto", "none", "lr", "tb", "both"], default="auto",
                   help="mirror symmetry of the design: auto (default) detects it from the "
                        "image; lr / tb / both force it; none disables. One half of a "
                        "symmetric design is converted and mirrored, so opposite motifs are "
                        "identical")
    p.add_argument("--no-average", dest="average", action="store_false",
                   help="decide every symmetric axis from its kept half only, never from both "
                        "halves together (faster; halves that match everywhere are averaged "
                        "by default)")
    p.add_argument("--piece", choices=list(PIECES), default=None,
                   help="the image is this piece of a mirror-symmetric carpet, named in the "
                        "image's own orientation: t/b = top/bottom half, l/r = left/right half "
                        "(mirrored on that axis), tl/tr/bl/br = a quarter (mirrored on both). "
                        "--width/--height are still the whole carpet's cm and the piece must "
                        "have the piece's ratio (the top half of 200x300 is 4:3, a quarter "
                        "2:3). The other axis is not measured or used; --no-average is implied; "
                        "not combined with --symmetry")
    p.add_argument("--part", action="store_true",
                   help="write the kept part only, as <name>_part.png + <name>_part.json "
                        "(no mirroring, no BMP/TIFF); edit it and finish with "
                        "python -m img2texcelle.assemble")
    p.add_argument("--debug-dir", default=None,
                   help="write regions.png (the label map before cleanup) here")
    return p


def make_options(p, a):
    """Options from the parsed arguments `a` of `build_parser()` `p`."""
    if a.piece and a.symmetry != "auto":
        p.error(f"--piece {a.piece} already fixes the mirror axes; drop --symmetry {a.symmetry}")
    try:
        palette = read_palette(a.palette) if a.palette else None
    except ValueError as e:
        p.error(f"--palette: {e}")
    return Options(
        width_cm=a.width, height_cm=a.height, reed=a.reed, density=a.density,
        colors=a.colors, palette=palette,
        merge=a.merge, min_area=a.min_area, sharpen=a.sharpen, symmetry=a.symmetry,
        average=a.average,
        piece=a.piece, stretch=a.stretch, fmt=a.format, part=a.part, debug_dir=a.debug_dir)


def main(argv=None):
    p = build_parser()
    a = p.parse_args(argv)
    opts = make_options(p, a)
    paths = prepare_run(a.src, "part" if a.part else a.format)
    try:
        convert(str(paths.source), str(paths.image), opts)
    except BaseException:
        discard_run(paths)
        raise
    if finish_run(paths):
        print(f"source moved to {paths.source_target}")
    print(f"run folder: {paths.run_dir}")
