"""Check a Texcelle design file: grid size, header resolution, palette use.

Usage: python check_design.py <design.bmp|design.tif> [more files ...]
"""
import sys

import numpy as np
from PIL import Image


def check(path):
    im = Image.open(path)
    w, h = im.size
    print(f"file: {path}")
    print(f"  format: {im.format}, mode: {im.mode}")
    print(f"  grid: {w} x {h}  (width odd: {w % 2 == 1}, height odd: {h % 2 == 1})")

    # BMP stores pixels per meter; PIL converts it to dpi. Texcelle writes reed/density there.
    dpi = im.info.get("dpi")
    if dpi:
        rx, ry = (round(float(v), 2) for v in dpi)
        print(f"  header resolution: {rx:g} x {ry:g}")
        print(f"  paper format if header = per meter: {rx / 10:g} / {ry / 10:g} (per 10 cm)")
        print(f"  carpet size if header = per meter: {w / rx * 100:.2f} x {h / ry * 100:.2f} cm")
    else:
        print(f"  header resolution: none (info keys: {sorted(im.info)})")

    if im.mode != "P":
        print("  not an indexed (palette) image")
        return
    idx = np.asarray(im)
    pal = im.getpalette()
    used, counts = np.unique(idx, return_counts=True)
    print(f"  palette indices used: {len(used)}  (index 0 used: {0 in used})")
    for i, c in zip(used, counts):
        r, g, b = pal[3 * i:3 * i + 3]
        print(f"    {i:3d}  #{r:02X}{g:02X}{b:02X}  {c} knots")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for p in sys.argv[1:]:
        check(p)
