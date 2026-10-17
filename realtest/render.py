"""A real Texcelle design -> the image the pipeline gets, plus the ideal answer.

python -m realtest.render [DESIGN.bmp ...]   (default: data/real_designs/*/*.bmp)

The design's pixel grid, palette and header reed / density give the carpet
size (W = Nx * 10 / reed cm, H = Ny * 10 / density cm, reed / density per
10 cm = the header / 10). The image has the source pixel count of a Gemini
4K output (3392 x 5056) at that ratio with square source pixels, and every
source pixel is the area-weighted mean of the design pixels it overlaps:
I = Wy C Wx^T per channel, W = overlap of source pixel i with pixel j.
PIL's BOX filter is not used: when enlarging it gives every source pixel to
one pixel and never mixes a source pixel on a pixel boundary.

Variants:
  aligned  no shift, no blur, PNG: the pipeline's errors on a clean input
  shifted  the pixels shifted back by 0.3 pixel in x and 0.2 in y (the
           part of the image the shifted grid leaves uncovered takes the
           edge pixel's color), a sigma 1 source px Gaussian blur, saved as
           JPEG with the quantization tables and subsampling of a Gemini
           output

The ideal answer: every yarn's 0/1 mask is drawn the same way (shift, blur;
no JPEG), read back onto the pipeline's (unshifted) pixel grid with the
transposed overlap matrices (each pixel = the area-weighted mean of the
source pixels it covers) and every pixel takes the yarn with the largest
share. A shift alone never changes it (a pixel keeps 0.7 x 0.8 = 0.56 of
its own yarn), a blur can: a lone 003 pixel keeps about 0.68 x 0.71 = 0.48.

Writes data/realtest/renders/<name>_aligned.png, <name>_shifted.jpg and
<name>_<variant>_ideal.png (indexed, the design's indices and palette).
"""

import argparse
import glob
import math
import os
from dataclasses import dataclass

import numpy as np
from PIL import Image, JpegImagePlugin
from scipy import ndimage, sparse

DESIGNS_GLOB = "data/real_designs/*/*.bmp"
RENDER_DIR = "data/realtest/renders"
GEMINI_AREA = 3392 * 5056            # source px of a Gemini Pro 4K output at 2:3
JPEG_LIKE = "data/carpet_1_2/carpet_1_2.jpg"
VARIANTS = {
    # name: (shift in pixels (x, y), blur sigma in source px, file extension)
    "aligned": ((0.0, 0.0), 0.0, ".png"),
    "shifted": ((0.3, 0.2), 1.0, ".jpg"),
}


@dataclass
class Design:
    name: str
    labels: np.ndarray    # (Ny, Nx) uint8, the file's palette indices
    palette: np.ndarray   # (256, 3) uint8, the file's palette
    used: np.ndarray      # the indices used by the design, ascending, 0 excluded
    reed: float     # per 10 cm
    density: float

    @property
    def grid(self):
        return self.labels.shape[1], self.labels.shape[0]

    @property
    def carpet_cm(self):
        return carpet_cm(*self.grid, self.reed, self.density)

    @property
    def colors(self):
        """The used yarns' colors (uint8 (K, 3)), in index order: the palette
        the pipeline is given."""
        return self.palette[self.used]


def read_design(path):
    """A Texcelle 8-bit BMP/TIFF: grid, palette, reed / density per 10 cm
    from the resolution fields (Texcelle writes ten times them as dpi:
    396.98 -> 39.7, 319.99 / 375.01 -> 32 / 37.5)."""
    im = Image.open(path)
    if im.mode != "P":
        raise SystemExit(f"ERROR: {path} is not an indexed image (mode {im.mode})")
    labels = np.asarray(im).copy()
    pal = im.getpalette() or []
    palette = np.zeros((256, 3), dtype=np.uint8)
    palette[:len(pal) // 3] = np.array(pal, dtype=np.uint8).reshape(-1, 3)
    used = np.unique(labels)
    used = used[used != 0]
    dpi = im.info.get("dpi")
    if not dpi:
        raise SystemExit(f"ERROR: {path} has no resolution fields (reed / density)")
    name = os.path.splitext(os.path.basename(path))[0]
    return Design(name, labels, palette, used, round(float(dpi[0]) / 10, 1),
                  round(float(dpi[1]) / 10, 1))


def carpet_cm(nx, ny, reed, density):
    """The carpet size the pixel grid comes from: (width_cm, height_cm)."""
    return nx * 10.0 / reed, ny * 10.0 / density


def image_size(width_cm, height_cm, area=GEMINI_AREA):
    """(W_px, H_px): `area` square source pixels at the carpet's ratio."""
    w = round(math.sqrt(area * width_cm / height_cm))
    return w, round(w * height_cm / width_cm)


def overlap(n_grid, n_px, shift=0.0):
    """Sparse (n_px, n_grid): the length of source pixel i ([i, i+1)) inside
    pixel j of the grid.

    Pixel j spans [(j - shift) s, (j + 1 - shift) s) source px with s = n_px
    / n_grid, clipped to the image; the first pixel starts at 0 and the last
    ends at n_px, so a part of the image the shifted grid leaves uncovered
    takes the edge pixel's color. Every row sums to 1."""
    s = n_px / n_grid
    edges = np.clip((np.arange(n_grid + 1) - shift) * s, 0.0, n_px)
    edges[0], edges[-1] = 0.0, float(n_px)
    rows, cols, vals = [], [], []
    for j in range(n_grid):
        a, b = edges[j], edges[j + 1]
        if b <= a:
            continue
        i = np.arange(math.floor(a), min(math.ceil(b), n_px))
        v = np.minimum(i + 1.0, b) - np.maximum(i.astype(np.float64), a)
        keep = v > 0
        rows.append(i[keep])
        cols.append(np.full(int(keep.sum()), j))
        vals.append(v[keep])
    return sparse.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                             shape=(n_px, n_grid))


def readback(w):
    """Sparse (n_grid, n_px) from an overlap matrix: every pixel is the
    area-weighted mean of the source pixels it covers."""
    area = np.asarray(w.sum(axis=0)).ravel()
    return sparse.csr_matrix(sparse.diags(1.0 / area) @ w.T)


def draw(values, wx, wy):
    """Pixel values (Ny, Nx) -> image (H, W) in source px: I = Wy C Wx^T."""
    return np.asarray(wx @ np.asarray(wy @ values).T).T


def blur(img, sigma):
    """Gaussian blur of a 2-D image, edges repeated."""
    return ndimage.gaussian_filter(img, sigma, mode="nearest") if sigma else img


def render(labels, palette, size, shift=(0.0, 0.0), sigma=0.0):
    """The design (indices into `palette`) drawn at `size` = (W, H) source px, as
    float64 (H, W, 3) (not rounded)."""
    ny, nx = labels.shape
    wx, wy = overlap(nx, size[0], shift[0]), overlap(ny, size[1], shift[1])
    out = np.empty((size[1], size[0], 3), dtype=np.float64)
    for c in range(3):
        out[..., c] = blur(draw(palette[labels, c].astype(np.float64), wx, wy), sigma)
    return out


def ideal_answer(labels, used, size, shift=(0.0, 0.0), sigma=0.0):
    """The yarn every pixel of the pipeline's grid should get from this
    image: each yarn's mask drawn like the image (no JPEG), read back onto
    the unshifted pixel grid, largest share wins. Returns the design's
    indices (Ny, Nx)."""
    ny, nx = labels.shape
    wx, wy = overlap(nx, size[0], shift[0]), overlap(ny, size[1], shift[1])
    rx, ry = readback(overlap(nx, size[0])), readback(overlap(ny, size[1]))
    share = np.empty((len(used), ny, nx), dtype=np.float64)
    for k, idx in enumerate(used.tolist()):
        img = blur(draw((labels == idx).astype(np.float64), wx, wy), sigma)
        share[k] = draw(img, rx, ry)
    return np.asarray(used, dtype=np.uint8)[share.argmax(axis=0)]


def to_uint8(img):
    return np.clip(np.round(img), 0, 255).astype(np.uint8)


def save_jpeg(rgb, path, like=JPEG_LIKE):
    """JPEG with the quantization tables and chroma subsampling of `like`."""
    ref = Image.open(like)
    Image.fromarray(rgb).save(path, format="JPEG", qtables=ref.quantization,
                              subsampling=JpegImagePlugin.get_sampling(ref))


def save_indexed_png(labels, palette, path):
    im = Image.fromarray(labels, "P")
    im.putpalette(palette.ravel().tolist())
    im.save(path, format="PNG")


def write_renders(design, out_dir=RENDER_DIR):
    """Both variants of `design`: {variant: (image path, ideal path)}."""
    os.makedirs(out_dir, exist_ok=True)
    size = image_size(*design.carpet_cm)
    nx, ny = design.grid
    print(f"{design.name}: {nx} x {ny} px, reed {design.reed:g} / density {design.density:g} "
          f"per 10 cm, "
          f"{design.carpet_cm[0]:.2f} x {design.carpet_cm[1]:.2f} cm, {len(design.used)} yarns "
          f"-> {size[0]} x {size[1]} source px ({size[0] / nx:.2f} x {size[1] / ny:.2f} source px "
          f"per pixel)",
          flush=True)
    paths = {}
    for variant, (shift, sigma, ext) in VARIANTS.items():
        rgb = to_uint8(render(design.labels, design.palette, size, shift, sigma))
        img_path = os.path.join(out_dir, f"{design.name}_{variant}{ext}")
        if ext == ".jpg":
            save_jpeg(rgb, img_path)
        else:
            Image.fromarray(rgb).save(img_path, format="PNG")
        del rgb
        ideal = ideal_answer(design.labels, design.used, size, shift, sigma)
        ideal_path = os.path.join(out_dir, f"{design.name}_{variant}_ideal.png")
        save_indexed_png(ideal, design.palette, ideal_path)
        differ = int((ideal != design.labels).sum())
        print(f"  {variant}: {img_path}; ideal answer differs from the design on {differ} px "
              f"({100 * differ / ideal.size:.3f}%)", flush=True)
        paths[variant] = (img_path, ideal_path)
    return paths


def design_paths(paths=None):
    return paths or sorted(glob.glob(DESIGNS_GLOB))


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m realtest.render",
                                description="Draw real Texcelle designs as pipeline input images.")
    p.add_argument("designs", nargs="*", help=f"design BMP/TIFF files (default {DESIGNS_GLOB})")
    p.add_argument("--out", default=RENDER_DIR, help=f"output folder (default {RENDER_DIR})")
    a = p.parse_args(argv)
    for path in design_paths(a.designs):
        write_renders(read_design(path), a.out)


if __name__ == "__main__":
    main()
