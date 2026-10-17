"""Pipeline output <-> the real design it was rendered from, pixel by pixel.

python -m realtest.compare DESIGN.bmp OUTPUT.bmp --min-area N --mode auto|none
    --variant aligned|shifted [--ideal IDEAL.png] [--regions regions.png] --out DIR

The output's colors are matched to the design's palette by RGB. A component
is a group of same-colored pixels touching in 8-connectivity. Every wrong
pixel gets exactly one type, tried in this order:
  input    the ideal answer differs from the design (none only: auto rebuilds
           the image around its axes, so the ideal answer does not hold there)
  thin     the pixel is in no 3 x 3 square of its own color in the design
  foreign  the output's color does not occur in the design's 3 x 3 around it
  edge     the rest
E = wrong / all pixels; E_p = (wrong - input) / all pixels (none only).

Unexpected errors (aligned only): wrong pixels that are neither in a design
component smaller than min_area nor (auto) asymmetric: for every axis the
output is exactly mirrored on, the design pixels that differ from their
mirror (i <-> N-1-i). A list to look at, not a pass condition.

A design component is lost when fewer than half of its pixels are right in
the output (counted by size: 1, 2-4, 5-19, 20+ pixels). Cleanup's share
(none only): pixels right in regions.png (before cleanup) and wrong in the
output, and the other way round. The 10 most frequent (right -> output)
color pairs among the wrong pixels, with their delta E.

Writes report.json, report.txt, unexpected.txt, errors.png (the error map:
right pixels in grey, every type in its own color) and crops.png (centre,
top-left corner, middle of the top edge: design | output | errors,
enlarged).
"""

import argparse
import json
import os
from collections import Counter

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from img2texcelle.color import rgb_to_lab

from .render import read_design

EIGHT = np.ones((3, 3), dtype=bool)
TYPES = ("input", "thin", "foreign", "edge")
TYPE_COLORS = {"input": (0, 90, 255), "thin": (255, 140, 0), "foreign": (220, 0, 0),
               "edge": (0, 170, 0)}
SIZE_BINS = ((1, 1), (2, 4), (5, 19), (20, None))
CROP = 64      # pixels per crop side
ZOOM = 6       # screen px per pixel in crops.png


def bin_name(lo, hi):
    return f"{lo}" if lo == hi else (f"{lo}+" if hi is None else f"{lo}-{hi}")


def to_design_indices(path, palette, used):
    """An image (indexed or RGB) -> the design's indices, matched by RGB; a
    color that is not a used yarn is an error."""
    rgb = np.asarray(Image.open(path).convert("RGB"))
    key = (rgb[..., 0].astype(np.int32) << 16) | (rgb[..., 1].astype(np.int32) << 8) | rgb[..., 2]
    labels = np.zeros(key.shape, dtype=np.uint8)
    found = np.zeros(key.shape, dtype=bool)
    seen = {}
    for idx in used.tolist():
        r, g, b = (int(v) for v in palette[idx])
        k = (r << 16) | (g << 8) | b
        if k in seen:
            raise SystemExit(f"ERROR: yarns {seen[k]} and {idx} have the same color #{k:06X}")
        seen[k] = idx
        hit = key == k
        labels[hit] = idx
        found |= hit
    if not found.all():
        ys, xs = np.nonzero(~found)
        bad = sorted({f"#{int(key[y, x]):06X}" for y, x in zip(ys[:1000], xs[:1000])})
        raise SystemExit(f"ERROR: {path}: {int((~found).sum())} pixels in colors that are not "
                         f"yarns of the design: {', '.join(bad[:10])}")
    return labels


def components(design, used):
    """[(color, component label map, sizes)] per used color, 8-connectivity."""
    out = []
    for idx in used.tolist():
        comp, n = ndimage.label(design == idx, structure=EIGHT)
        out.append((idx, comp, np.bincount(comp.ravel(), minlength=n + 1)))
    return out


def mirrored_axes(labels):
    """The axes the pixel map is exactly mirrored on: 'lr' and/or 'tb'."""
    axes = []
    if np.array_equal(labels, labels[:, ::-1]):
        axes.append("lr")
    if np.array_equal(labels, labels[::-1]):
        axes.append("tb")
    return axes


def classify(design, out, used, ideal=None):
    """The type of every wrong pixel: uint8 map, 0 = right, 1 + TYPES index."""
    wrong = design != out
    kind = np.zeros(design.shape, dtype=np.uint8)
    left = wrong.copy()
    if ideal is not None:
        hit = left & (ideal != design)
        kind[hit] = 1 + TYPES.index("input")
        left &= ~hit
    thin = np.zeros(design.shape, dtype=bool)
    foreign = np.zeros(design.shape, dtype=bool)
    for idx in used.tolist():
        mask = design == idx
        thin |= mask & ~ndimage.binary_opening(mask, structure=EIGHT)
        foreign |= (out == idx) & ~ndimage.binary_dilation(mask, structure=EIGHT)
    for name, sel in (("thin", thin), ("foreign", foreign)):
        hit = left & sel
        kind[hit] = 1 + TYPES.index(name)
        left &= ~hit
    kind[left] = 1 + TYPES.index("edge")
    return kind


def lost_components(comps, right):
    """{bin: [lost, total]}: components with fewer than half their pixels right."""
    stats = {bin_name(lo, hi): [0, 0] for lo, hi in SIZE_BINS}
    for _, comp, sizes in comps:
        ok = np.bincount(comp.ravel(), weights=right.ravel(), minlength=len(sizes))
        for lo, hi in SIZE_BINS:
            sel = np.zeros(len(sizes), dtype=bool)
            sel[1:] = sizes[1:] >= lo
            if hi is not None:
                sel &= sizes <= hi
            stats[bin_name(lo, hi)][0] += int((ok[sel] < 0.5 * sizes[sel]).sum())
            stats[bin_name(lo, hi)][1] += int(sel.sum())
    return stats


def confused_pairs(design, out, palette, n=10):
    """The n most frequent (right, output) index pairs among the wrong pixels,
    with the delta E (CIE76) between the two colors."""
    wrong = design != out
    pairs = Counter(zip(design[wrong].tolist(), out[wrong].tolist())).most_common(n)
    lab = rgb_to_lab(palette).astype(np.float64)
    return [{"right": a, "output": b, "pixels": c,
             "right_hex": hex_of(palette[a]), "output_hex": hex_of(palette[b]),
             "delta_e": round(float(np.linalg.norm(lab[a] - lab[b])), 1)}
            for (a, b), c in pairs]


def hex_of(rgb):
    return "#" + "".join(f"{int(v):02X}" for v in rgb)


def compare(design, out, palette, used, min_area, mode, variant, ideal=None, regions=None):
    """The numbers of one run. `design`, `out`, `ideal`, `regions` are pixel
    maps in the design's indices; `ideal` and `regions` count only in mode
    none. Returns (numbers dict, type map)."""
    if out.shape != design.shape:
        raise SystemExit(f"ERROR: output {out.shape[1]} x {out.shape[0]} pixels, design "
                         f"{design.shape[1]} x {design.shape[0]}")
    total = design.size
    none = mode == "none"
    kind = classify(design, out, used, ideal if none else None)
    wrong = kind > 0
    counts = {t: int((kind == 1 + i).sum()) for i, t in enumerate(TYPES) if none or t != "input"}
    res = {"mode": mode, "variant": variant, "pixels": total, "grid": [design.shape[1], design.shape[0]],
           "min_area": min_area, "wrong": int(wrong.sum()), "E": float(wrong.sum()) / total,
           "types": counts}
    if none:
        res["E_p"] = float(wrong.sum() - counts["input"]) / total
    if none and ideal is not None:
        res["ideal_differs"] = int((ideal != design).sum())

    comps = components(design, used)
    right = ~wrong
    res["lost_components"] = lost_components(comps, right)

    axes = mirrored_axes(out)
    res["output_mirrored"] = axes
    unexpected = None
    if variant == "aligned":
        small = np.zeros(design.shape, dtype=bool)
        for _, comp, sizes in comps:
            tiny = sizes < min_area
            tiny[0] = False
            small |= tiny[comp]
        expected = small.copy()
        if mode == "auto":
            asym = np.zeros(design.shape, dtype=bool)
            if "lr" in axes:
                asym |= design != design[:, ::-1]
            if "tb" in axes:
                asym |= design != design[::-1]
            res["asymmetric_design_pixels"] = int(asym.sum())
            expected |= asym
        res["small_component_pixels"] = int(small.sum())
        unexpected = wrong & ~expected
        res["unexpected"] = int(unexpected.sum())

    if none and regions is not None:
        before = regions == design
        res["cleanup"] = {"broke": int((before & wrong).sum()), "fixed": int((~before & right).sum()),
                          "regions_wrong": int((~before).sum())}
    res["confused"] = confused_pairs(design, out, palette)
    return res, kind, unexpected


def grey(design, palette):
    """The design as light grey (the background of the error map)."""
    rgb = palette[design].astype(np.float32)
    luma = rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    g = (175 + 0.3 * luma).astype(np.uint8)
    return np.repeat(g[..., None], 3, axis=-1)


def error_map(design, kind, palette):
    img = grey(design, palette)
    for i, t in enumerate(TYPES):
        img[kind == 1 + i] = TYPE_COLORS[t]
    return img


def crop_boxes(nx, ny, size=CROP):
    """(name, x0, y0) of the centre, the top-left corner and the middle of the top edge."""
    s = min(size, nx, ny)
    cx, cy = max(0, nx // 2 - s // 2), max(0, ny // 2 - s // 2)
    return [("centre", cx, cy), ("top-left corner", 0, 0), ("top edge middle", cx, 0)], s


def crops_image(design, out, errors, palette, zoom=ZOOM):
    """For every crop box: design | output | errors side by side, enlarged."""
    ny, nx = design.shape
    boxes, s = crop_boxes(nx, ny)
    tile, gap, head = s * zoom, 8, 18
    im = Image.new("RGB", (3 * tile + 4 * gap, len(boxes) * (tile + head + gap) + gap), "white")
    draw = ImageDraw.Draw(im)
    for r, (name, x0, y0) in enumerate(boxes):
        top = gap + r * (tile + head + gap)
        draw.text((gap, top), f"{name}: pixels x {x0}-{x0 + s - 1}, y {y0}-{y0 + s - 1}   "
                              f"(design | output | errors)", fill="black")
        panels = (palette[design[y0:y0 + s, x0:x0 + s]], palette[out[y0:y0 + s, x0:x0 + s]],
                  errors[y0:y0 + s, x0:x0 + s])
        for c, arr in enumerate(panels):
            p = Image.fromarray(np.ascontiguousarray(arr, dtype=np.uint8)).resize(
                (tile, tile), Image.Resampling.NEAREST)
            im.paste(p, (gap + c * (tile + gap), top + head))
    return im


def summary_text(res):
    """The report as text (report.txt)."""
    pct = lambda v: f"{100 * v:.3f}%"
    lines = [f"mode {res['mode']}, variant {res['variant']}, grid {res['grid'][0]} x {res['grid'][1]} "
             f"= {res['pixels']} pixels, min area {res['min_area']}",
             f"E = {pct(res['E'])} ({res['wrong']} wrong pixels)"]
    if "E_p" in res:
        lines.append(f"E_p = {pct(res['E_p'])} (ideal answer differs from the design on "
                     f"{res.get('ideal_differs', 0)} pixels)")
    lines.append("types: " + ", ".join(f"{t} {n}" for t, n in res["types"].items()))
    lines.append("lost components: " + ", ".join(f"{b}: {lost}/{n}"
                                                 for b, (lost, n) in res["lost_components"].items()))
    lines.append(f"output mirrored on: {', '.join(res['output_mirrored']) or 'none'}")
    if "unexpected" in res:
        extra = (f", asymmetric design pixels {res['asymmetric_design_pixels']}"
                 if "asymmetric_design_pixels" in res else "")
        lines.append(f"unexpected: {res['unexpected']} (small-component pixels "
                     f"{res['small_component_pixels']}{extra})")
    if "cleanup" in res:
        c = res["cleanup"]
        lines.append(f"cleanup: broke {c['broke']}, fixed {c['fixed']} "
                     f"(regions.png wrong on {c['regions_wrong']})")
    lines.append("confused colors (right -> output, pixels, delta E):")
    for p in res["confused"]:
        lines.append(f"  {p['right']:3d} {p['right_hex']} -> {p['output']:3d} {p['output_hex']}  "
                     f"{p['pixels']:7d}  dE {p['delta_e']}")
    lines.append("errors.png: grey = right, " + ", ".join(
        f"{t} = #{''.join(f'{v:02X}' for v in c)}" for t, c in TYPE_COLORS.items()))
    return "\n".join(lines) + "\n"


def write_outputs(res, kind, unexpected, design, out, palette, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    errors = error_map(design, kind, palette)
    Image.fromarray(errors).save(os.path.join(out_dir, "errors.png"))
    crops_image(design, out, errors, palette).save(os.path.join(out_dir, "crops.png"))
    with open(os.path.join(out_dir, "report.json"), "w") as f:
        json.dump(res, f, indent=1)
        f.write("\n")
    with open(os.path.join(out_dir, "report.txt"), "w") as f:
        f.write(summary_text(res))
    if unexpected is not None:
        with open(os.path.join(out_dir, "unexpected.txt"), "w") as f:
            f.write("x\ty\tright\toutput\ttype\n")
            for y, x in zip(*np.nonzero(unexpected)):
                f.write(f"{x}\t{y}\t{design[y, x]} {hex_of(palette[design[y, x]])}\t"
                        f"{out[y, x]} {hex_of(palette[out[y, x]])}\t{TYPES[kind[y, x] - 1]}\n")


def compare_files(design_path, output_path, min_area, mode, variant, out_dir,
                  ideal_path=None, regions_path=None, extra=None):
    """`compare` on files; `extra` is added to the numbers (report.json)."""
    d = read_design(design_path)
    out = to_design_indices(output_path, d.palette, d.used)
    ideal = to_design_indices(ideal_path, d.palette, d.used) if ideal_path else None
    regions = to_design_indices(regions_path, d.palette, d.used) if regions_path else None
    res, kind, unexpected = compare(d.labels, out, d.palette, d.used, min_area, mode, variant,
                                    ideal, regions)
    res.update(extra or {})
    write_outputs(res, kind, unexpected, d.labels, out, d.palette, out_dir)
    return res


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m realtest.compare",
                                description="Compare a pipeline output with the real design.")
    p.add_argument("design")
    p.add_argument("output")
    p.add_argument("--min-area", type=int, required=True)
    p.add_argument("--mode", choices=["auto", "none"], required=True)
    p.add_argument("--variant", choices=["aligned", "shifted"], required=True)
    p.add_argument("--ideal", default=None, help="the variant's ideal answer (none only)")
    p.add_argument("--regions", default=None, help="regions.png of the run (none only)")
    p.add_argument("--out", required=True, help="folder for the report and images")
    a = p.parse_args(argv)
    res = compare_files(a.design, a.output, a.min_area, a.mode, a.variant, a.out, a.ideal, a.regions)
    print(summary_text(res), end="")


if __name__ == "__main__":
    main()
