"""Color space, palette parsing and the automatic yarn palette."""

import os

import numpy as np


def rgb_to_lab(rgb):
    """sRGB uint8 array (..., 3) -> CIE Lab float32 (..., 3), D65."""
    c = rgb.astype(np.float32) / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    m = np.array([[0.4124, 0.3576, 0.1805],
                  [0.2126, 0.7152, 0.0722],
                  [0.0193, 0.1192, 0.9505]], dtype=np.float32)
    xyz = c @ m.T / np.array([0.95047, 1.0, 1.08883], dtype=np.float32)
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16.0 / 116.0)
    lab = np.stack([116.0 * f[..., 1] - 16.0,
                    500.0 * (f[..., 0] - f[..., 1]),
                    200.0 * (f[..., 1] - f[..., 2])], axis=-1)
    return lab.astype(np.float32)


def sq_dist(x, centers):
    """Squared distances (N, K) between points (N, 3) and centers (K, 3)."""
    return ((x * x).sum(1)[:, None] - 2.0 * x @ centers.T
            + (centers * centers).sum(1)[None, :])


def parse_hex(item):
    """'#RRGGBB' (or 'RRGGBB', either case) -> [r, g, b]; None if it is not one."""
    h = item.strip().lstrip("#")
    if len(h) != 6 or any(c not in "0123456789abcdefABCDEF" for c in h):
        return None
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def parse_palette(text):
    """'#RRGGBB,#RRGGBB,...' -> uint8 (K, 3)."""
    colors = []
    for item in text.split(","):
        rgb = parse_hex(item)
        if rgb is None:
            raise ValueError(f"bad palette color: {item!r} (use #RRGGBB, or name a palette file)")
        colors.append(rgb)
    return np.array(colors, dtype=np.uint8)


def read_palette_txt(path):
    """A palette file -> uint8 (K, 3), one yarn per line, either a
    <name>_palette.txt line (index, R, G, B, #RRGGBB, tab-separated; R, G, B
    and the hex must agree) or a #RRGGBB (either case). An empty file and an
    empty or broken line are errors naming the line."""
    colors = []
    with open(path) as f:
        for n, line in enumerate(f, start=1):
            text = line.strip()
            rgb = parse_hex(text)
            if rgb is None:
                fields = text.split("\t")
                if len(fields) == 5 and all(v.strip().isdigit() for v in fields[:4]):
                    rgb = [int(v) for v in fields[1:4]]
                    if max(rgb) > 255 or parse_hex(fields[4]) != rgb:
                        rgb = None
            if rgb is None:
                raise ValueError(f"{path} line {n}: {text!r} is not a yarn color (use #RRGGBB, or "
                                 f"index<TAB>R<TAB>G<TAB>B<TAB>#RRGGBB as in a _palette.txt)")
            colors.append(rgb)
    if not colors:
        raise ValueError(f"{path}: no yarn colors")
    return np.array(colors, dtype=np.uint8)


def read_palette(value):
    """--palette: the colors of the file `value` names (`read_palette_txt`),
    else of '#RRGGBB,#RRGGBB,...'."""
    return read_palette_txt(value) if os.path.isfile(value) else parse_palette(value)


def hex_color(rgb):
    r, g, b = (int(v) for v in rgb)
    return f"#{r:02X}{g:02X}{b:02X}"


def auto_palette(rgb, lab, keep, colors, merge, bin_de=4.0, min_bin=20, iterations=60, seed=0):
    """Up to `colors` yarn colors from the image. Returns (palette uint8
    (K, 3), shares (K,)), sorted by pixel share.

    The sample is the pixels in `keep` (not edge blends: `unmix.edge_blends`;
    all pixels when that is under 1%). Its Lab colors are put in `bin_de`
    delta E cubes, cubes under `min_bin` pixels are dropped (noise, stray
    blends), and k-means++ runs on the cubes weighted by the square root of
    their pixel count. Counting pixels, the field color took most clusters
    and a motif color on 2% of the image none (musa2 at 8 colors: 5 colors,
    no blue, no green); the square root still lets a large area outweigh a
    small one, but a small area of its own color gets a cluster. Clusters
    closer than `merge` delta E are merged; a color is the mean RGB of its
    pixels.
    """
    if keep.sum() < 0.01 * keep.size:
        keep = np.ones_like(keep)
    x = lab[keep]
    key = np.floor(x / bin_de).astype(np.int64)
    key = (key[:, 0] + 64) << 32 | (key[:, 1] + 64) << 16 | (key[:, 2] + 64)
    _, inv, cnt = np.unique(key, return_inverse=True, return_counts=True)
    inv = inv.ravel()
    lab_sum = np.stack([np.bincount(inv, weights=x[:, c]) for c in range(3)], -1)
    del x
    x_rgb = rgb[keep]
    rgb_sum = np.stack([np.bincount(inv, weights=x_rgb[:, c]) for c in range(3)], -1)
    del x_rgb, inv, key
    big = cnt >= min_bin
    if big.any():
        lab_sum, rgb_sum, cnt = lab_sum[big], rgb_sum[big], cnt[big]
    cen = (lab_sum / cnt[:, None]).astype(np.float32)
    wt = np.sqrt(cnt.astype(np.float64))

    # weighted k-means++ on the cubes
    rng = np.random.default_rng(seed)
    k = min(colors, len(cen))
    centers = [cen[rng.choice(len(cen), p=wt / wt.sum())]]
    for _ in range(1, k):
        d = np.maximum(sq_dist(cen, np.array(centers)).min(1), 0) * wt
        if d.sum() <= 0:
            break
        centers.append(cen[rng.choice(len(cen), p=d / d.sum())])
    centers = np.array(centers, dtype=np.float32)
    for _ in range(iterations):
        assign = sq_dist(cen, centers).argmin(1)
        for j in range(len(centers)):
            sel = assign == j
            if sel.any():
                centers[j] = (cen[sel] * wt[sel, None]).sum(0) / wt[sel].sum()
    assign = sq_dist(cen, centers).argmin(1)

    clusters = []  # [pixels, lab_sum, rgb_sum]
    for j in range(len(centers)):
        sel = assign == j
        if sel.any():
            clusters.append([int(cnt[sel].sum()), lab_sum[sel].sum(0), rgb_sum[sel].sum(0)])

    # merge near-identical clusters, closest pair first
    while len(clusters) > 1:
        means = np.array([c[1] / c[0] for c in clusters])
        d = np.sqrt(np.maximum(sq_dist(means, means), 0))
        np.fill_diagonal(d, np.inf)
        a, b = np.unravel_index(d.argmin(), d.shape)
        if d[a, b] >= merge:
            break
        clusters[a] = [clusters[a][i] + clusters[b][i] for i in range(3)]
        del clusters[b]

    clusters.sort(key=lambda c: -c[0])
    total = sum(c[0] for c in clusters)
    palette = np.array([np.round(c[2] / c[0]) for c in clusters], dtype=np.uint8)
    return palette, np.array([c[0] / total for c in clusters])


def smooth_chroma(lab, radius=2, sigma_s=1.5, sigma_l=6.0, rows=256):
    """Joint bilateral filter on a/b guided by L.

    JPEG stores color at half resolution, so single pixels get reddish or
    greenish tints (e.g. brown spots at the tip of a blue line). Lightness is
    reliable, so chroma is averaged only over neighbors of similar lightness:
    tints vanish while thin lines keep their own color.

    Runs on tiles of `rows` rows plus `radius` rows around them (the same
    values as the whole image at once, faster: the tile stays in the cache).
    """
    h = lab.shape[0]
    out = np.empty_like(lab)
    for y0 in range(0, h, rows):
        y1 = min(y0 + rows, h)
        a, b = max(0, y0 - radius), min(h, y1 + radius)
        out[y0:y1] = _smooth_chroma(lab[a:b], radius, sigma_s, sigma_l)[y0 - a:y1 - a]
    return out


def _smooth_chroma(lab, r, sigma_s, sigma_l):
    """`smooth_chroma` on one tile, edge-padded at its own borders."""
    h, w, _ = lab.shape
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
