# KnotVision

**From a customer's photo of a carpet to a weave-ready Texcelle design, automatically.**

A customer comes with a phone photo of a carpet and wants one woven like it. KnotVision turns that photo into the file the loom runs on, in two stages:

1. **Photo → design.** An image model (Google Gemini or OpenAI GPT Image) redraws the photo as a clean, flat design image: seen straight from above, flat, with solid colors and hard edges.
2. **Design → loom file.** `img2texcelle` maps that image onto the loom's point grid and writes an indexed BMP/TIFF for **Texcelle** (carpet/weaving CAD), in which every pixel is one point of the loom and every color is one yarn.

```mermaid
flowchart LR
    A["Customer photo<br/>angle, light, folds,<br/>background, low resolution"] -->|"gen generate<br/>Gemini / GPT Image"| B["Flat design image<br/>top-down, flat colors"]
    B -->|"split + gen upscale<br/>(optional, more detail)"| C["Detailed quarter"]
    B --> D["img2texcelle<br/>point grid, yarns,<br/>symmetry, cleanup"]
    C --> D
    D --> E["Texcelle BMP / TIFF<br/>+ yarn palette"]
```

## Why this exists

### What the loom needs

A woven carpet is a grid of points, and the design file says which yarn goes on every point. The grid comes from the carpet's size and two loom settings: the **reed** (tarak, points per 10 cm across) and the **density** (atkı, rows per 10 cm along). A 200 × 300 cm carpet at reed 40 and density 50 is 800 × 1500 = **1.2 million points**. For the file to be weavable:

- it has exactly that grid, with the reed and density in the file header the way Texcelle writes them;
- it holds only the yarn colors (a handful, usually not more than 15), and every pixel is exactly one of them;
- it has no stray single points, no speckles and no in-between colors along the edges: each of them is a wrong knot in the carpet;
- it keeps lines one point wide and motifs of a few points (real designs are made of them: in one real, weave-ready design 21% of all points lie in strokes one point wide);
- it is exactly mirror-symmetric where the design is, because an asymmetric motif is the first thing a weaver notices.

### What the customer brings

A photo taken with a phone, often sent over WhatsApp. It is very far from that grid:

- **Angle**: the carpet is photographed hanging on a wall or lying on the floor, never from exactly above. The rectangle becomes a trapezoid and the motifs at the far edge are squeezed.
- **Not flat**: folds, waves, a curled corner.
- **Light**: window light on one side, shadows, the sheen of the pile and the camera's white balance. One yarn shows up as dozens of shades, and two yarns can look the same.
- **Frame**: the floor, a wall or a curtain around the carpet, or a border cut off.
- **Surface**: pile texture, worn areas, fringes.
- **Resolution**: a typical photo is 960 × 1280 pixels and JPEG-compressed. That is fewer rows than the 1500 rows of the carpet above, so the photo cannot even fill the grid point by point.

### How it is done today

A pattern designer (desenci) closes this gap by hand. They set up the grid in Texcelle and redraw the carpet point by point while looking at the photo: they straighten what the angle bent, guess the motifs hidden by a fold or a reflection, decide which of the photo's many shades is which yarn, draw the border bands, mirror the quarters so the carpet comes out symmetric, and clean up stray points. On a grid of a million points or more this is long, repetitive and skilled work. The designer's time goes into copying an existing design instead of making a new one, and the result depends on who drew it.

### Why a simple resize does not work

The obvious shortcut is to resize the photo to the grid and reduce it to a few colors. The result cannot be woven, and every part of this tool exists because of one of the ways that shortcut fails:

- The angle, the folds and the background stay in the design.
- Shading and highlights turn into slivers of yarns of the same hue.
- Resizing averages neighbouring colors, so every edge between two yarns gets a fringe of a third color that is not a yarn.
- Giving every point its nearest yarn breaks thin lines into beads and leaves speckles everywhere.

## How it works

### Stage 1: photo → flat design (`img2texcelle.gen`)

One call to Google Gemini (Nano Banana) or OpenAI (GPT Image) with the photo and a prompt from `prompts/`. The default prompt (`prompts/generate.txt`) asks the model to keep the layout, every motif and the colors, and to change only how the carpet is drawn: a straight top-down view, the carpet perfectly flat and filling the frame, the border visible on all four sides, solid flat colors with hard edges, eight clearly distinct colors. The photo's own ratio includes the background and the angle, so the carpet's ratio is given with `--aspect` (2:3 for 200 × 300 cm): a 960 × 1280 phone photo came back from Gemini as a 3392 × 5056 flat design image.

For finer motifs, cut out a quarter on the design's real mirror axes (`img2texcelle.split --symmetric`) and let the model redraw that quarter at the full output size (`gen upscale`): every motif gets about four times the pixels. The converter mirrors the quarter back into the whole carpet (`--piece`).

The model redraws the picture, so it can change or invent details: look at every result before the next step and run it again if needed. Each call is one paid image (Gemini Flash 4K $0.151, Pro 4K $0.24).

### Stage 2: design → loom file (`img2texcelle`)

1. **Grid**: the point grid from the carpet's cm, reed and density. The image's ratio is kept: `--width` stays and the height follows the image (the new size is printed), or `--stretch` fits it into the given size, by at most 10%.
2. **Symmetry**: the mirror axes are measured, also when they are off centre (a medallion drawn above the middle). Only one half or quarter is converted and then mirrored, so opposite motifs are identical point for point, and the run only computes that part.
3. **Yarns**: given (`--palette`) or found in the image (`--colors`). The palette is written to a text file that can be edited and given back.
4. **Edges**: a source pixel on an edge between two yarns is split into those two yarns ("60% brown, 40% cream"), never turned into a third color.
5. **Vote**: every point takes the yarn that covers most of its area, sharpened so that one-point lines and small motifs survive; straight band edges are straightened.
6. **Cleanup**: single stray points take the color around them. Nothing larger is touched, because real designs are made of tiny details.
7. **Output**: an 8-bit indexed BMP or TIFF laid out like a real Texcelle design (index 0 is reserved black, the yarns start at 1, reed and density × 10 in the header) plus the palette as text.

The output format was checked against two real, weave-ready Texcelle designs. `realtest/` draws those designs as the images the converter would get, converts them back and compares the result with the original point by point.

## Install

Python 3.10 or newer.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[test]"   # pillow, numpy, scipy, google-genai, openai (+ pytest)
```

For stage 1, put the API key into a `.env` file in the project root (or the environment): `GEMINI_API_KEY=...` for Gemini, `OPENAI_API_KEY=...` for OpenAI. The converter itself needs no key and no network.

## From photo to loom file

A 200 × 300 cm carpet, reed 40, density 50, mirror-symmetric both ways:

```bash
# 1. the customer's photo -> a flat design image at the carpet's ratio: data/photo/photo_gen.jpg (photo.jpg is moved into data/photo/)
.venv/bin/python -m img2texcelle.gen generate data/photo.jpg --aspect 2:3

# 2. look at it, then cut the bottom-left quarter on the real mirror axes -> data/photo/photo_gen_bl.png
.venv/bin/python -m img2texcelle.split data/photo/photo_gen.jpg --parts 4 --keep bl --symmetric

# 3. optional: redraw the quarter in more detail -> data/photo/photo_gen_bl_up.jpg
.venv/bin/python -m img2texcelle.gen upscale data/photo/photo_gen_bl.png

# 4. the loom file of the whole carpet -> data/photo/photo_gen_bl_up.bmp + photo_gen_bl_up_palette.txt
.venv/bin/python -m img2texcelle data/photo/photo_gen_bl_up.jpg --width 200 --height 300 --reed 40 --density 50 --colors 8 --piece bl
```

5. Zoom into the BMP. If a yarn color is off, fix it in `photo_gen_bl_up_palette.txt` and run step 4 again with `--palette data/photo/photo_gen_bl_up_palette.txt` instead of `--colors 8` (it writes `photo_gen_bl_up_2.bmp`; nothing is ever overwritten).

A design that is not symmetric skips steps 2 and 3 and converts the whole image: `.venv/bin/python -m img2texcelle data/photo/photo_gen.jpg --width 200 --height 300 --reed 40 --density 50 --colors 8`.

## The converter

```bash
.venv/bin/python -m img2texcelle IMAGE --width CM --height CM --reed R --density D [options]
```

The input is a flat image: square pixels, a ratio near the carpet's, no shading, and more pixels than the grid in both directions. That is what stage 1 produces; a design that is already drawn flat can be given directly.

| option | meaning |
|---|---|
| `--width`, `--height` | the carpet's size in cm (always the whole carpet, also with `--piece`) |
| `--reed`, `--density` | points per 10 cm across (tarak) and rows per 10 cm along (atkı) |
| `--colors N` | the yarns come from the image, up to N (default 8) |
| `--palette` | the yarns are known: `"#510A15,#FEF7D4,..."` or a file (a `*_palette.txt` or one `#RRGGBB` per line) |
| `--merge` | auto colors closer than this delta E are merged (default 6) |
| `--symmetry` | `auto` (default: a clear axis is used, an unclear one is named in a warning) / `none` / `lr` / `tb` / `both` |
| `--piece` | `t` / `b` / `l` / `r` / `tl` / `tr` / `bl` / `br`: the image is that half or quarter of a mirror-symmetric carpet |
| `--no-average` | decide every axis from its kept half only: faster, the output changes slightly |
| `--min-area` | areas smaller than this many points take the surrounding color (default 2: single points only; 0 / 1 = off) |
| `--sharpen` | how strongly thin lines and small motifs are kept (default 1, 0 = plain area vote) |
| `--stretch` | fit the image into the given cm size, stretching it by at most 10% |
| `--part` | write only the kept part for editing (see below) |
| `--format` | `bmp` (default) or `tiff` |
| `--debug-dir` | write `regions.png`, the yarns before cleanup |

`python -m img2texcelle --help` explains every option.

### Editing before mirroring

`--part` writes only the half or quarter that is converted (`<name>_part.png` + `<name>_part.json`) instead of the loom file. Edit it in any image editor, keeping to the palette colors, then mirror it into the full file; the source image is not needed for this:

```bash
.venv/bin/python -m img2texcelle data/photo/photo_gen.jpg --width 200 --height 300 --reed 40 --density 50 --colors 8 --symmetry both --part
.venv/bin/python -m img2texcelle.assemble data/photo/photo_gen_part.png
```

## Other tools

**`img2texcelle.split`**: cuts an image into halves or quarters as lossless PNGs.

```bash
.venv/bin/python -m img2texcelle.split IMAGE --parts 2 --axis lr               # left/right halves (tb = top/bottom)
.venv/bin/python -m img2texcelle.split IMAGE --parts 4 --keep tl               # only the top-left quarter
.venv/bin/python -m img2texcelle.split IMAGE --parts 4 --keep bl --symmetric   # cut on the real mirror axes
.venv/bin/python -m img2texcelle.split IMAGE --parts 2 --axis tb --shift 0,-256  # set the axis by hand (128 px above the centre)
```

**`img2texcelle.gen`**: one image call per command, `generate` (a new design from a photo) or `upscale` (redraw an image in more detail).

- `--provider google` (default) or `openai`; `--model` picks the model (`pro` / `banana` / `flash` / `lite` for Google, `sunburst` / `flare` / `2` for OpenAI, or a full model id).
- The prompt is the whole text of a file under `prompts/`: `prompts/<subcommand>.txt` by default, or `--prompt name.txt` for another one. Write a prompt for a different carpet type or for OpenAI into its own file.
- Every result is saved with a `<name>_api.json` next to it: model, size, seed, the prompt sent, input and output hashes, usage and time. With Google the seed is recorded, so a result can be tried again.
- An option the chosen provider does not take is an error before any call, so no money is spent on a wrong command. `python -m img2texcelle.gen generate --help` lists all options.

## Files and folders

Every image gets its own folder, and everything made from it goes there. An image loose in `data/` (or anywhere else) gets `data/<name>/` and is moved there by the first command that succeeds on it; an image already in such a folder stays where it is, and its outputs are written next to it. A second run writes `<name>_2.*`, then `<name>_3.*`; nothing is ever overwritten. `data/` is not in git.

| file | content |
|---|---|
| `<name>.bmp` / `.tiff` | the loom file: 8-bit indexed, uncompressed, index 0 reserved, the yarns from 1 |
| `<name>_palette.txt` | one line per yarn: `index`, R, G, B, `#RRGGBB`; edit it and give it back with `--palette` |
| `<name>_part.png` / `.json` | with `--part`: the kept part and what `assemble` needs to finish it |
| `<name>_gen.jpg` / `_up.jpg` + `_api.json` | stage 1 results (`.png` with OpenAI) |

## Limits

- **The image model redraws.** It can change, drop or invent motifs, and its output is not aligned to its input point for point. Compare every stage 1 result with the photo before going on.
- **Model colors are not yarn colors.** The automatic palette can come out slightly off (blues tend to turn greyish); fix the palette file and run again with `--palette`.
- **A tone with no yarn of its own** becomes the nearest yarn, and on a very fine grid it can turn into specks of the two nearest yarns. Add the yarn to the palette if the tone matters.
- **Symmetry copies one side.** A motif that exists on one side only is lost; use `--symmetry none` for such a design.
- **Shading in the design image** becomes slivers of same-hue yarns. The remedy is a flatter stage 1 result, not a converter option.

## Tests

```bash
.venv/bin/python -m pytest            # synthetic designs end to end, edge, vote and palette rules, folder rules, the gen step with fake API clients
.venv/bin/python -m realtest.golden   # every reference conversion bit for bit (needs the reference data in data/)
.venv/bin/python -m realtest.run      # real Texcelle designs drawn as images, converted back and compared point by point
```


## License

[MIT](LICENSE)
